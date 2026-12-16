"""Batch processing: runs each product through AI -> image -> ad -> video -> Excel -> publish
on a background thread and reports progress through a thread-safe event queue."""
from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from .config import Settings
from .excel_exporter import ExcelExporter
from .llm_client import LLMClient, LLMConfig
from .chem_data import ChemLookup, draw_structure_svg
from .media_studio import MediaStudio, ProductPhoto
from .models import JobOptions, JobResult, ProductInput
from .publishers import FacebookPublisher, PublishLedger, WebsitePublisher
from .spec_card import SpecCardMaker, apply_text_specs, description_html, product_page_html
from .utils import CancelledError, TempWorkspace, cleanup_stale_temp, get_logger, slugify
from .video_maker import VideoMaker
from .vision_qa import VisionQA

log = get_logger("pipeline")


class Pipeline:
    """Processes a single product. Collaborators can be injected (used by tests)."""

    def __init__(self, settings: Settings, *, llm: LLMClient | None = None, media: MediaStudio | None = None,
                 video: VideoMaker | None = None, website: WebsitePublisher | None = None,
                 facebook: FacebookPublisher | None = None, chem: ChemLookup | None = None,
                 qa: VisionQA | None = None):
        self.settings = settings
        eff = settings.effective()
        self.cfg = eff
        self.brand = eff["brand"]
        self.llm = llm or LLMClient(LLMConfig.from_settings(eff["ai"]))
        self.qa = qa or VisionQA(eff.get("vision_qa", {}), eff.get("ai", {}))
        self.media = media or MediaStudio(self.brand, eff["image_search"], photo_cfg=eff.get("product_photo", {}),
                                          stock_cfg=eff.get("stock_photos", {}), qa=self.qa)
        if media is not None and qa is not None:
            self.media.qa = qa
        self.chem = chem or ChemLookup(eff.get("chem_data", {}))
        self.spec = SpecCardMaker(self.brand, eff.get("spec_card", {}), self.chem)
        self.video = video or VideoMaker(self.brand, eff["video"])
        self.website = website or WebsitePublisher(eff["website"])
        self.facebook = facebook or FacebookPublisher(eff["facebook"])
        self.out_root = settings.output_dir()
        self.excel = ExcelExporter(self.out_root / eff["excel"].get("file_name", "product_catalog.xlsx"),
                                   eff["excel"])
        self.ledger = PublishLedger(self.out_root / "publish_ledger.json")
        self.attempts = int(eff["app"].get("max_retries", 3))
        self.backoff = float(eff["app"].get("retry_backoff_seconds", 2.0))

    def run(self, job: JobResult, opts: JobOptions, stop: threading.Event,
            notify: Callable[[JobResult], None] = lambda j: None) -> JobResult:
        assert job.input is not None
        job.status, job.started_at = "running", time.time()

        def step(name: str) -> None:
            if stop.is_set():
                raise CancelledError("stopped by user")
            job.step = name
            notify(job)

        tmp = TempWorkspace(self.out_root / "_tmp", keep=bool(self.cfg["app"].get("keep_temp_files")))
        try:
            # 1. AI data -------------------------------------------------------
            step("AI data")
            job.product = self.llm.generate_product(job.input, self.brand, attempts=self.attempts,
                                                    backoff=self.backoff, stop_event=stop)
            # 1b. Verified chemical data (PubChem) --------------------------------
            if job.product.is_single_chemical and self.chem.enabled:
                step("Chemical data")
                try:
                    self.chem.enrich(job.product)
                except Exception as exc:  # offline or PubChem busy: keep the AI's data
                    log.warning("PubChem lookup failed for %s: %s (using the AI's data)", job.name, exc)
            # 1c. Chemical specs and bonds as text in the description and caption
            try:
                apply_text_specs(job.product, self.cfg.get("text_specs", {}))
            except Exception as exc:  # never lose the AI text over this
                log.warning("Could not add the spec text for %s: %s", job.name, exc)
            out_dir = self.out_root / time.strftime("%Y-%m-%d") / slugify(job.product.product_name)
            out_dir.mkdir(parents=True, exist_ok=True)
            job.output_dir = str(out_dir)
            (out_dir / "product.json").write_text(json.dumps(job.product.to_dict(), indent=2, ensure_ascii=False),
                                                  encoding="utf-8")
            (out_dir / "facebook_caption.txt").write_text(job.product.facebook_short_caption, encoding="utf-8")
            (out_dir / "website_description.txt").write_text(job.product.website_full_description, encoding="utf-8")

            # 2. Image + ad ----------------------------------------------------
            photo = ProductPhoto()
            pcfg = self.cfg.get("product_photo", {}) or {}
            ad_style = (opts.ad_style or pcfg.get("ad_style") or "design").lower()
            use_ai_ad = opts.generate_ad_image and ad_style == "ai"
            if opts.generate_ad_image or opts.generate_video or opts.generate_spec_card:
                step("Product photo")
                try:
                    photo = self.media.get_product_photo(job.product, tmp.path,
                                                         local_image=job.input.extra.get("image", ""),
                                                         input_name=job.input.name, stop_event=stop,
                                                         skip_ai=use_ai_ad)
                    if photo.source:
                        kept = out_dir / ("source" + Path(photo.source).suffix.lower())
                        kept.write_bytes(Path(photo.source).read_bytes())
                        job.source_image = str(kept)
                    if photo.cutout is not None:
                        photo.cutout.save(out_dir / "cutout.png")
                    if photo.credit:
                        (out_dir / "photo_credit.json").write_text(json.dumps(photo.credit, indent=2,
                                                                              ensure_ascii=False), encoding="utf-8")
                except CancelledError:
                    raise
                except Exception as exc:
                    job.errors.append(f"image: {exc}")
                    log.warning("Photo step failed for %s: %s (using the printed-bag mock-up)", job.name, exc)
            qa_report: dict = {}
            if photo.qa_rejected:
                qa_report["rejected_photos"] = photo.qa_rejected
            if opts.generate_ad_image:
                scene = None
                if use_ai_ad:
                    step("AI ad image")
                    use_mine = opts.ai_use_my_photo if opts.ai_use_my_photo is not None else bool(
                        pcfg.get("ai_use_my_photo", True))
                    scene = self.media.ai_scene(job.product, tmp.path, photo.source, photo.kind, use_mine)
                    if scene is not None:
                        scene.save(out_dir / "ai_scene.png")
                        v = self.media.qa.check_photo(job.product, scene)
                        if not v.ok:
                            qa_report["ai_scene"] = v.to_dict()
                            job.errors.append(f"AI QA refused the AI ad image ({v.reason}); used the built-in design")
                            scene = None
                    else:
                        job.errors.append("AI ad image could not be made; used the built-in design")
                step("Ad image")
                job.ad_image = str(self.media.make_ad(job.product, photo.cutout, out_dir / "ad.png",
                                                      photo=photo.photo, ai_scene=scene, photo_kind=photo.kind))
                if self.media.qa.check_ads:
                    step("AI quality check")
                    v = self.media.qa.check_ad(job.product, job.ad_image)
                    qa_report["ad"] = v.to_dict()
                    own = photo.kind in ("input", "folder")
                    if not v.ok and (scene is not None or (photo.source and not own)):
                        # the picture is the likely problem: remake the ad with the printed-bag mock-up
                        log.info("AI QA failed the ad for %s; remaking it without the found photo.", job.name)
                        job.ad_image = str(self.media.make_ad(job.product, None, out_dir / "ad.png"))
                        v = self.media.qa.check_ad(job.product, job.ad_image)
                        qa_report["ad_remade"] = v.to_dict()
                        if v.ok:  # don't use the refused photo in the video, spec card or page either
                            for f in [job.source_image, str(out_dir / "cutout.png"),
                                      str(out_dir / "photo_credit.json")]:
                                if f and Path(f).is_file():
                                    Path(f).unlink()
                            job.source_image = ""
                            photo = ProductPhoto(qa_rejected=photo.qa_rejected)
                    if not v.ok:
                        why = v.reason or "; ".join(v.problems) or "no reason given"
                        job.errors.append(f"AI QA: the ad needs a look ({why})")
                notify(job)
            if qa_report:
                (out_dir / "qa_report.json").write_text(json.dumps(qa_report, indent=2, ensure_ascii=False),
                                                        encoding="utf-8")

            # 2b. Spec card + structure + product page --------------------------
            structure = None
            if job.product.is_single_chemical and job.product.smiles:
                try:  # the bond structure picture, used by the website description and the video
                    structure = self.spec.structure(job.product)
                    if structure is not None:
                        structure.save(out_dir / "structure.png")
                        job.structure_image = str(out_dir / "structure.png")
                except Exception as exc:
                    log.warning("Structure drawing failed for %s: %s", job.name, exc)
            if opts.generate_spec_card and job.product.is_single_chemical:
                step("Spec card")
                try:
                    job.spec_card = str(self.spec.make(job.product, out_dir / "spec_card.png",
                                                       photo=photo.photo, structure=None))
                    notify(job)
                except CancelledError:
                    raise
                except Exception as exc:
                    job.errors.append(f"spec card: {exc}")
                    log.warning("Spec card failed for %s: %s", job.name, exc)
            try:
                svg = draw_structure_svg(job.product.smiles, self.spec.bond_color, self.spec.label_color)
                photo_rel = Path(job.source_image).name if job.source_image else (
                    "ad.png" if job.ad_image else "")
                page = product_page_html(job.product, self.brand, photo_rel=photo_rel, structure_svg=svg,
                                         spec_card_rel="spec_card.png" if job.spec_card else "")
                (out_dir / "product_page.html").write_text(page, encoding="utf-8")
                job.product_page = str(out_dir / "product_page.html")
                (out_dir / "website_description.html").write_text(description_html(job.product), encoding="utf-8")
            except Exception as exc:
                log.warning("Product page HTML failed for %s: %s", job.name, exc)

            # 3. Video ---------------------------------------------------------
            if opts.generate_video:
                step("Video")
                try:
                    job.video = str(self.video.make_video(job.product, Path(job.ad_image) if job.ad_image else None,
                                                          photo.cutout, out_dir / "promo.mp4", tmp.path / "video",
                                                          stop_event=stop, structure=structure))
                except CancelledError:
                    raise
                except Exception as exc:
                    job.errors.append(f"video: {exc}")
                    log.error("Video failed for %s: %s", job.name, exc)

            # 4. Publish -------------------------------------------------------
            skip_dupes = bool(self.cfg["app"].get("skip_already_published", True))
            if opts.upload_website:
                step("Website upload")
                prev = self.ledger.get(job.product.product_name, "website") if skip_dupes else None
                if prev:
                    job.website_result = f"skipped (already uploaded {prev.get('at', '')})"
                    log.info("%s already uploaded to the website on %s; skipping.", job.name, prev.get("at"))
                else:
                    try:
                        job.website_result = self.website.publish(job, attempts=self.attempts, backoff=self.backoff,
                                                                  stop_event=stop, artifacts_dir=out_dir)
                        self.ledger.record(job.product.product_name, "website", {"result": job.website_result})
                    except CancelledError:
                        raise
                    except Exception as exc:
                        job.website_result = "failed"
                        job.errors.append(f"website: {exc}")
                        log.error("Website upload failed for %s: %s", job.name, exc)
            if opts.post_facebook:
                step("Facebook post")
                prev = self.ledger.get(job.product.product_name, "facebook") if skip_dupes else None
                if prev:
                    job.facebook_result = f"skipped (already posted {prev.get('at', '')})"
                    log.info("%s already posted to Facebook on %s; skipping.", job.name, prev.get("at"))
                else:
                    try:
                        job.facebook_result = self.facebook.publish(job, attempts=self.attempts, backoff=self.backoff,
                                                                    stop_event=stop)
                        self.ledger.record(job.product.product_name, "facebook", {"result": job.facebook_result})
                    except CancelledError:
                        raise
                    except Exception as exc:
                        job.facebook_result = "failed"
                        job.errors.append(f"facebook: {exc}")
                        log.error("Facebook post failed for %s: %s", job.name, exc)

            # 5. Excel (last, so it records publish results) ----------------------
            if opts.export_excel:
                step("Excel")
                try:
                    self.excel.add_job(job)
                except Exception as exc:
                    job.errors.append(f"excel: {exc}")
                    log.error("Excel export failed for %s: %s", job.name, exc)

            job.status = "partial" if job.errors else "done"
        except CancelledError:
            job.status = "cancelled"
        except Exception as exc:
            job.status = "failed"
            job.errors.append(str(exc))
            log.error("%s failed: %s", job.name, exc)
        finally:
            tmp.cleanup()
            job.step = ""
            job.finished_at = time.time()
            notify(job)
        return job


class BatchRunner:
    """Runs jobs one after another on a daemon thread. Events go to ``events`` as (kind, payload)."""

    def __init__(self, settings: Settings, events: "queue.Queue[tuple[str, Any]]",
                 pipeline_factory: Callable[[Settings], Pipeline] = Pipeline):
        self.settings = settings
        self.events = events
        self.pipeline_factory = pipeline_factory
        self.stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.jobs: list[JobResult] = []

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, items: list[ProductInput], opts: JobOptions) -> list[JobResult]:
        if self.running:
            raise RuntimeError("A batch is already running.")
        self.stop_event.clear()
        self.jobs = [JobResult(input=it) for it in items]
        for j in self.jobs:
            self.events.put(("job", j))
        self._thread = threading.Thread(target=self._run, args=(list(self.jobs), replace(opts)),
                                        name="batch-runner", daemon=True)
        self._thread.start()
        return self.jobs

    def stop(self) -> None:
        self.stop_event.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _run(self, jobs: list[JobResult], opts: JobOptions) -> None:
        started = time.time()
        try:
            removed = cleanup_stale_temp(self.settings.output_dir() / "_tmp")
            if removed:
                log.info("Removed %d leftover temp folders.", removed)
            pipeline = self.pipeline_factory(self.settings)
        except Exception as exc:
            log.error("Could not start the batch: %s", exc)
            for j in jobs:
                j.status, j.errors = "failed", [str(exc)]
                self.events.put(("job", j))
            self.events.put(("batch_done", {"done": 0, "failed": len(jobs), "seconds": 0}))
            return
        log.info("Batch started: %d product(s).", len(jobs))
        for idx, job in enumerate(jobs, start=1):
            if self.stop_event.is_set():
                job.status = "cancelled"
                self.events.put(("job", job))
                continue
            log.info("[%d/%d] %s", idx, len(jobs), job.input.name if job.input else "?")
            pipeline.run(job, opts, self.stop_event, notify=lambda j: self.events.put(("job", j)))
            self.events.put(("progress", (idx, len(jobs))))
        summary = {s: sum(1 for j in jobs if j.status == s) for s in ("done", "partial", "failed", "cancelled")}
        summary["seconds"] = round(time.time() - started, 1)
        log.info("Batch finished: %s", summary)
        self.events.put(("batch_done", summary))

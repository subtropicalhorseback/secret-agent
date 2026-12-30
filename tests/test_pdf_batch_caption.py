#!/usr/bin/env python3
"""media_dispatch_batch: a caption sent with several PDFs reaches the model.

Run:  venv/bin/python3 tests/test_pdf_batch_caption.py

Before 20 Nov 2026 the batch path called process_pdf_upload with no caption,
no domain and no info dict, so two PDFs sent under one instruction came back
as two bare ingest receipts and the instruction was dropped on the floor. The
single-attachment path (media_dispatch) had always handled it.

These drive the real media_dispatch_batch with the network, the daemon and the
PDF reader stubbed out, and assert on what the chat model was asked.
"""

import asyncio
import os
import sys
import os as _os_wl, tempfile as _tf_wl
_os_wl.environ.setdefault("CHIP_WORKLOG_DIR", _tf_wl.mkdtemp(prefix="worklog_test_"))  # keep test traffic out of data/worklog
_os_wl.environ.setdefault("CHIP_BUFFER_DIR", _tf_wl.mkdtemp(prefix="buffer_test_"))  # never the real chat buffers
_os_wl.environ.setdefault("CHIP_WEBLOG_DIR", _tf_wl.mkdtemp(prefix="weblog_test_"))
_os_wl.environ.setdefault("CHIP_WEB_DB", _tf_wl.mkdtemp(prefix="webdb_test_") + "/web.db")
_os_wl.environ.setdefault("CHIP_WORK_DB", _tf_wl.mkdtemp(prefix="workdb_test_") + "/work.db")
import tempfile
_os_wl.environ.setdefault("CHIP_OFFICE_CACHE", _tf_wl.mkdtemp(prefix="office_cache_test_"))

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import coordinator


class Harness:
    """Replace everything media_dispatch_batch reaches outside itself, and
    record what it tried to do."""

    def __init__(self):
        self.asked     = []      # (prompt, tier) handed to the chat model
        self.delivered = []      # (text, tag) sent back to the user
        self.ingested  = []      # (filename, domain) handed to the PDF ingest

    def __enter__(self):
        self.dir = tempfile.TemporaryDirectory()
        att_dir  = os.path.join(self.dir.name, "attachments")
        os.makedirs(att_dir, exist_ok=True)
        self._saved = {k: getattr(coordinator, k) for k in
                       ("SIGNAL_CONFIG_DIR", "SYNCTHING_DIR", "send_signal",
                        "process_pdf_upload", "ask_cloud", "deliver_response",
                        "log_to_buffer", "load_history", "load_context")}
        coordinator.SIGNAL_CONFIG_DIR = self.dir.name
        coordinator.SYNCTHING_DIR     = os.path.join(self.dir.name, "sync")

        async def send_signal(session, text, recipient=None):
            return True

        async def process_pdf_upload(session, sender, save_path, raw_filename,
                                     domain="unclassified", info=None):
            assert save_path.endswith(".part"), \
                f"an upload must land on .part, not in the watched folder: {save_path}"
            self.ingested.append((raw_filename, domain))
            name = "20261120_" + raw_filename.split("_")[-1].replace(".pdf", "") + ".pdf"
            if info is not None:
                info["filename"] = name
                info["text"]     = f"FULL TEXT OF {raw_filename}"
                info["path"]     = save_path[:-5]
            return f"PDF ingested: {name}"

        async def ask_cloud(session, prompt, sender, tier=None, history=None, **kw):
            self.asked.append((prompt, tier))
            return "the model's answer", "[Opus]"

        async def deliver_response(session, text, sender, tag=None, **kw):
            self.delivered.append((text, tag))

        coordinator.send_signal        = send_signal
        coordinator.process_pdf_upload = process_pdf_upload
        coordinator.ask_cloud          = ask_cloud
        coordinator.deliver_response   = deliver_response
        coordinator.log_to_buffer      = lambda *a, **k: None
        coordinator.load_history       = lambda *a, **k: []
        coordinator.load_context       = lambda *a, **k: "system"
        return self

    def __exit__(self, *exc):
        for k, v in self._saved.items():
            setattr(coordinator, k, v)
        self.dir.cleanup()

    def attach(self, att_id, name):
        """Write a fake inbound attachment where the coordinator will find it."""
        path = os.path.join(self.dir.name, "attachments", att_id)
        open(path, "wb").write(b"%PDF-1.4 fake " + name.encode())
        return {"contentType": "application/pdf", "id": att_id, "filename": name}


SENDER = "+15555550199"


async def case_caption_reaches_both_pdfs():
    with Harness() as h:
        atts = [h.attach("aaaa1111", "a.pdf"), h.attach("bbbb2222", "b.pdf")]
        await coordinator.media_dispatch_batch(None, SENDER,
                                               "which of these two quotes is cheaper?",
                                               atts, "1795195204322")
    assert len(h.asked) == 1, f"expected one chat call for the pair, got {len(h.asked)}"
    prompt, _tier = h.asked[0]
    assert prompt.startswith("which of these two quotes is cheaper?"), prompt[:120]
    assert "FULL TEXT OF 1795195204322_0199_1_aa1111.pdf" in prompt, "first PDF's text missing"
    assert "FULL TEXT OF 1795195204322_0199_2_bb2222.pdf" in prompt, "second PDF's text missing"
    assert "2 documents" in prompt, "the model was not told how many documents it has"
    assert any("Saved as" in t for t, _ in h.delivered), "no record of what was saved"
    return "a caption with two PDFs reaches the model with both documents"


async def case_no_caption_keeps_receipts():
    """Unchanged behaviour: nothing typed, so the ingest receipts are the reply
    and no chat call is made."""
    with Harness() as h:
        atts = [h.attach("aaaa1111", "a.pdf"), h.attach("bbbb2222", "b.pdf")]
        await coordinator.media_dispatch_batch(None, SENDER, "", atts, "1795195204322")
    assert not h.asked, "a chat call was made with no caption to act on"
    assert len(h.delivered) == 2, f"expected two receipts, got {h.delivered}"
    return "with no caption the ingest receipts are still the reply"


async def case_single_pdf_in_a_batch():
    """A batch of one captioned PDF reads like the single-attachment path."""
    with Harness() as h:
        atts = [h.attach("aaaa1111", "a.pdf")]
        await coordinator.media_dispatch_batch(None, SENDER, "add this to recipes",
                                               atts, "1795195204322")
    prompt, _ = h.asked[0]
    assert "a document" in prompt and "1 documents" not in prompt, prompt[:200]
    return "one captioned PDF in a batch is described in the singular"


async def case_domain_and_model_prefixes():
    # The domain comes from the household's own config, never hardcoded here.
    import chip_config
    domain = chip_config.PREFIX_DOMAINS[0]
    with Harness() as h:
        atts = [h.attach("aaaa1111", "a.pdf"), h.attach("bbbb2222", "b.pdf")]
        await coordinator.media_dispatch_batch(None, SENDER, f"o: {domain}: file these",
                                               atts, "1795195204322")
    prompt, tier = h.asked[0]
    assert prompt.startswith("file these"), f"prefixes left in the caption: {prompt[:60]!r}"
    assert tier == "cloud_opus", f"o: prefix ignored, tier={tier}"
    assert all(d == domain for _, d in h.ingested), \
        f"domain prefix not passed to ingest: {h.ingested}"
    return "model and domain prefixes are honoured, not pasted into the caption"


async def case_mixed_pdf_and_image():
    """A PDF and an image together: the PDF still gets the caption, and the
    image path is left to its own call."""
    with Harness() as h:
        atts = [h.attach("aaaa1111", "a.pdf"),
                {"contentType": "image/jpeg", "id": "cccc3333"}]
        open(os.path.join(h.dir.name, "attachments", "cccc3333"), "wb").write(b"\xff\xd8fake")
        try:
            await coordinator.media_dispatch_batch(None, SENDER, "what is in these?",
                                                   atts, "1795195204322")
        except Exception:
            pass          # the image call reaches out to Gemini; only the PDF half is under test
    assert h.asked, "the PDF's caption was dropped when an image shared the message"
    assert "FULL TEXT OF" in h.asked[0][0]
    return "a PDF keeps its caption when an image shares the message"


async def case_budget_is_shared():
    """Many PDFs must not blow past the single-document character budget."""
    with Harness() as h:
        async def big(session, sender, save_path, raw_filename, domain="unclassified", info=None):
            if info is not None:
                info["filename"] = raw_filename
                info["text"]     = "x" * 100000
            return "ok"
        coordinator.process_pdf_upload = big
        atts = [h.attach(f"dddd{i}{i}{i}{i}", f"{i}.pdf") for i in range(4)]
        await coordinator.media_dispatch_batch(None, SENDER, "summarise these",
                                               atts, "1795195204322")
    prompt, _ = h.asked[0]
    assert len(prompt) < 70000, f"prompt ran to {len(prompt)} chars"
    assert prompt.count("truncated at") == 4, "each oversized document should say it was cut"
    return "four large PDFs share the 60k budget instead of multiplying it"



def _deck(path):
    """A two-slide deck with invented content."""
    import pptx
    pres = pptx.Presentation()
    s = pres.slides.add_slide(pres.slide_layouts[1])
    s.shapes.title.text = "Gravel Path Proposal"
    s.placeholders[1].text_frame.text = "Budget is 900 thalers"
    s.notes_slide.notes_text_frame.text = "Ask about drainage"
    pres.save(path)


class _NoVault:
    """process_office_upload indexes the deck; never the real vault in a test."""
    def __enter__(self):
        from skills import vault_ingest
        self.mod, self.orig, self.calls = vault_ingest, vault_ingest.ingest_text, []
        vault_ingest.ingest_text = lambda text, name, **kw: self.calls.append((name, kw)) or 1
        return self

    def __exit__(self, *exc):
        self.mod.ingest_text = self.orig


async def case_pptx_alone_is_read_not_seen():
    """A deck sent alone is never a picture for the vision model. It
    must reach the chat model as slide text, with one reply, even when the
    phone labels it application/octet-stream."""
    with Harness() as h, _NoVault() as v:
        path = os.path.join(h.dir.name, "attachments", "dddd4444")
        _deck(path)
        att = {"contentType": "application/octet-stream", "id": "dddd4444", "filename": "Path plan.pptx"}
        await coordinator.media_dispatch(None, SENDER, "what does it cost?", att, "1795195204322")
        assert len(h.asked) == 1, f"one model call, got {len(h.asked)}"
        prompt = h.asked[0][0]
        assert prompt.startswith("what does it cost?"), prompt[:120]
        assert "PowerPoint deck" in prompt and "Budget is 900 thalers" in prompt \
            and "Speaker notes: Ask about drainage" in prompt, prompt[:400]
        assert len(h.delivered) == 1 and h.delivered[0][0].startswith("(Saved as "), h.delivered
        saved = os.listdir(os.path.join(h.dir.name, "sync", "media"))
        assert saved and saved[0].endswith("_Path-plan.pptx"), saved
        assert v.calls and v.calls[0][0] == saved[0], v.calls
    return "a deck alone is read as slides, saved under its own name, one reply"


async def case_pptx_and_pdf_share_a_caption():
    with Harness() as h, _NoVault():
        _deck(os.path.join(h.dir.name, "attachments", "eeee5555"))
        atts = [h.attach("aaaa1111", "a.pdf"),
                {"contentType": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                 "id": "eeee5555", "filename": "deck.pptx"}]
        await coordinator.media_dispatch_batch(None, SENDER, "compare these", atts, "1795195204322")
        assert len(h.asked) == 1, f"one model call, got {len(h.asked)}"
        prompt = h.asked[0][0]
        assert "2 documents" in prompt and "FULL TEXT OF" in prompt and "Gravel Path Proposal" in prompt, \
            prompt[:400]
    return "a deck and a PDF under one caption reach the model together"


async def case_old_ppt_without_a_name():
    """An old .ppt with no file name and no useful MIME type is known by its
    bytes, converted by LibreOffice and read; no vision call for a deck with
    no pictures."""
    import shutil
    from skills import documents
    if not shutil.which("soffice"):
        return "skipped: LibreOffice not installed"
    with Harness() as h, _NoVault():
        src = os.path.join(h.dir.name, "src.pptx")
        _deck(src)
        old = documents.soffice_convert(src, "ppt", os.path.join(h.dir.name, "conv"))
        os.replace(old, os.path.join(h.dir.name, "attachments", "ffff6666"))
        def no_vision(*a, **k):
            raise AssertionError("a deck with no pictures must not reach the vision model")
        orig, documents.describe_visuals = documents.describe_visuals, no_vision
        try:
            att = {"contentType": "application/octet-stream", "id": "ffff6666"}
            await coordinator.media_dispatch(None, SENDER, "", att, "1795195204322")
        finally:
            documents.describe_visuals = orig
        assert len(h.asked) == 1, f"one model call, got {len(h.asked)}: {h.delivered}"
        prompt = h.asked[0][0]
        assert "Budget is 900 thalers" in prompt and "converted from .ppt" in prompt, prompt[:400]
        assert h.delivered[0][0].startswith("(Saved as ") and ".ppt)" in h.delivered[0][0], h.delivered
    return "an old .ppt with no name is converted and read, one reply"

class _FakeResp:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    async def json(self):
        return {"candidates": [{"content": {"parts": [{"text": "gemini saw them"}]}}]}


class _FakeSession:
    def __init__(self):
        self.posts = []

    def post(self, url, json=None, **k):
        self.posts.append(json)
        return _FakeResp()


async def case_two_photos_two_files_and_the_senders_model():
    """2 Dec 2026: two photos in one message were both saved as "…_.jpg.jpg"
    (signal-cli ids end in ".jpg") and went to Gemini whatever the sender's
    model. Each photo gets its own file; a Claude-tier sender gets one Claude
    call with both; with no caption every photo is described, numbered."""
    with Harness() as h:
        atts = []
        for i, a in enumerate(["7Xq2mN4pL9aB.jpg", "Zr8kT1vW3cDe.jpg"]):
            open(os.path.join(h.dir.name, "attachments", a), "wb").write(b"\xff\xd8photo" + bytes([i]))
            atts.append({"contentType": "image/jpeg", "id": a})
        # 25 Dec 2026: WITH a caption the photos go to the tool loop (photo_turn), both of them,
        # on the prefix's model; with no caption every photo is described in one vision call.
        turns, real_pt = [], coordinator.photo_turn

        async def spy_photo_turn(session, sender, caption, images, tier, history):
            turns.append((caption, images, tier))
            return "both photos, with tools", "[Opus]"
        coordinator.photo_turn = spy_photo_turn
        try:
            await coordinator.media_dispatch_batch(None, SENDER, "o: which fence post is straighter?",
                                                   atts, "1796227019747")
        finally:
            coordinator.photo_turn = real_pt
        media = os.path.join(h.dir.name, "sync", "media")
        saved = sorted(os.listdir(media))
        assert len(saved) == 2, f"expected two files, got {saved}"
        assert len({open(os.path.join(media, f), "rb").read() for f in saved}) == 2, "one photo overwrote the other"
        assert turns and len(turns[0][1]) == 2, f"the tool loop did not get both photos: {turns}"
        assert turns[0][2] == "cloud_opus", turns[0][2]
        assert turns[0][0] == "which fence post is straighter?", turns[0][0]
        assert h.delivered and h.delivered[-1][0] == "both photos, with tools", h.delivered
        seen, real = [], coordinator.claude_vision_sync
        coordinator.claude_vision_sync = lambda system, history, images, text, model: (
            seen.append((images, text, model)) or "both photos")
        try:
            await coordinator.media_dispatch_batch(None, SENDER, "o:", atts, "1796227019749")
        finally:
            coordinator.claude_vision_sync = real
        assert seen and len(seen[0][0]) == 2, f"the Claude call did not get both photos: {seen}"
        assert seen[0][2] == coordinator.MODELS["cloud_opus"], seen[0][2]
        assert seen[0][1].startswith("Describe what you see") and "Photo 2" in seen[0][1], seen[0][1]
        assert h.delivered and h.delivered[-1][0] == "both photos", h.delivered
        sess = _FakeSession()
        await coordinator.media_dispatch_batch(sess, SENDER, "", atts, "1796227019748")
        assert sess.posts, f"no Gemini call for a Gemini-tier sender: {h.delivered}"
        parts = sess.posts[0]["contents"][-1]["parts"]
        assert sum("inline_data" in p for p in parts) == 2, "Gemini did not get both photos"
        assert parts[0]["text"].startswith("Describe what you see") and "Photo 1" in parts[0]["text"], parts[0]
    return "two photos: two files, the sender's model, both photos in one call, numbered"


CASES = [
    case_caption_reaches_both_pdfs,
    case_no_caption_keeps_receipts,
    case_single_pdf_in_a_batch,
    case_domain_and_model_prefixes,
    case_mixed_pdf_and_image,
    case_budget_is_shared,
    case_pptx_alone_is_read_not_seen,
    case_pptx_and_pdf_share_a_caption,
    case_old_ppt_without_a_name,
    case_two_photos_two_files_and_the_senders_model,
]


async def main():
    failures = 0
    for case in CASES:
        try:
            note = await asyncio.wait_for(case(), timeout=30)
            print(f"  ok   {case.__name__}: {note}")
        except AssertionError as e:
            failures += 1
            print(f"  FAIL {case.__name__}: {e}")
        except asyncio.TimeoutError:
            failures += 1
            print(f"  FAIL {case.__name__}: the case itself never finished")
    print(f"\n{len(CASES) - failures}/{len(CASES)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

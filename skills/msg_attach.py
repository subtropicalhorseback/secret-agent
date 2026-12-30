"""
skills/msg_attach.py — send a file Chip already made to a household member (FIX-0022)
=====================================================================================
msg_user_file: one Signal message to one household user carrying files from
Chip's documents folder, unchanged (signal-cli reads the file itself), with the
message as the caption. Files resolve exactly as email_me's do
(google_tools.read_upload, no extra roots): only data/documents, no paths
outside it, no symlinks or hard links, allowed types only, under MAX_BYTES.
`chile_lesson_today` lets code pick today's lesson PDF (skills/chile/tools.py),
so a job never guesses a file name. From the pipeline's lessons on (FIX-0023)
that file is the build the pipeline put in the shared folder, in data/chile/pdf:
that folder is reachable ONLY through chile_lesson_today, never through files.

Who: an admin's turn may send to any household member. Any other person's turn
may use it only inside a scheduled job (jobs are made by an admin), and only to
that job's own person. Everywhere else it is not even offered. The relay
(msg_user) is untouched: no summary, no attribution line, the words go as written.
"""
import os

MAX_FILES = 3
MAX_BYTES = 25 * 1024 * 1024      # all files together; Signal's own limit is 100 MB
MAX_MESSAGE = 1500

CHIP_TOOLS = [{
    "name": "msg_user_file",
    "description": (
        "Send a household member a Signal message with a file Chip already made attached, "
        "byte-for-byte (e.g. a PDF from create_document). files: names in Chip's documents "
        "folder, exactly as create_document reported them; nothing outside that folder can go. "
        "chile_lesson_today: true attaches today's Chile lesson PDF (code finds it; if there is "
        "none today, nothing is sent and you are told why). message: the words that go with it. "
        "In a scheduled job only the job's own person can be sent to."),
    "input_schema": {"type": "object", "properties": {
        "recipient": {"type": "string", "description": "one household member, by name"},
        "message": {"type": "string", "description": "the text sent with the file(s)"},
        "files": {"type": "array", "items": {"type": "string"},
                  "description": f"file names in the documents folder (max {MAX_FILES})"},
        "chile_lesson_today": {"type": "boolean",
                               "description": "attach today's Chile lesson PDF"}},
        "required": ["recipient", "message"]},
    "any_user": True,      # a scheduled job for a non-admin runs as that person; gated below
}]


def _turn():
    from skills import send_gate
    return send_gate.current()


def _is_admin(phone):
    import chip_config
    return chip_config.USERS.get(phone, {}).get("tier") == "admin"


def _job_turn(t):
    return bool(t is not None and t.internal and getattr(t, "job", None))


def chip_available():
    """Offered in an admin's turn or a scheduled job's turn, never in anyone
    else's own messages (the documents folder holds the admin's papers)."""
    t = _turn()
    return bool(t is not None and (_is_admin(t.sender) or _job_turn(t)))


def resolve(names, chile_lesson_today=False, today=None):
    """[(real path, size)] or raise google_tools.UploadRefused with the reason."""
    from skills import google_tools
    names = [str(n).strip() for n in (names or []) if str(n or "").strip()]
    todo = [(n, ()) for n in names]                          # data/documents only
    if chile_lesson_today:
        from skills.chile import tools as chile_tools
        path, why = chile_tools.todays_lesson_pdf(today)
        if not path:
            raise google_tools.UploadRefused(f"no Chile lesson to send today: {why}")
        # The one way into the pipeline's PDF folder: code chose this file from the
        # pipeline's delivery record. The same read_upload guards still apply.
        todo.append((path, (chile_tools.pipeline_pdf_dir(),)))
    if not todo:
        raise google_tools.UploadRefused("no file named")
    if len(todo) > MAX_FILES:
        raise google_tools.UploadRefused(f"{len(todo)} files (limit {MAX_FILES})")
    out, total, seen = [], 0, set()
    for n, roots in todo:
        data, real, _ext = google_tools.read_upload(n, extra_roots=roots)
        total += len(data)
        if total > MAX_BYTES:
            raise google_tools.UploadRefused(
                f"{os.path.basename(real)}: over the {MAX_BYTES / (1024 * 1024):g} MB limit")
        if real not in seen:
            seen.add(real)
            out.append((real, len(data)))
    return out


async def chip_tool(name, tool_input, *, sender, tier, session):
    import chip_config
    from skills import google_tools
    if name != "msg_user_file":
        return f"unknown tool {name}"
    a = tool_input or {}
    t = _turn()
    job = _job_turn(t)
    if t is None or t.sender != sender or not (_is_admin(sender) or job):
        return "Not sent: files go out only from an admin's message or a scheduled job."
    who = str(a.get("recipient") or "").strip()
    phone = chip_config.phone_by_name(who)
    if not phone or phone not in chip_config.USERS:
        return f"Not sent: {who or 'no one'} is not a household member. {chip_config.known_users_line()}"
    if not _is_admin(sender) and phone != sender:
        return "Not sent: a scheduled job can send files only to its own person."
    message = str(a.get("message") or "").strip()
    if not message:
        return "Not sent: write the message that goes with the file."
    if len(message) > MAX_MESSAGE:
        return f"Not sent: the message is {len(message)} characters (limit {MAX_MESSAGE})."
    try:
        files = resolve(a.get("files"), bool(a.get("chile_lesson_today")))
    except google_tools.UploadRefused as e:
        if job:      # a job's run with nothing to send is a quiet, successful run
            return (f"Nothing was sent ({e}). This scheduled run has nothing to send: end the "
                    f"turn with no text and use no other tool to message anyone.")
        return f"Not sent: {e}."
    from coordinator import send_signal_file      # looked up now, never bound at import
    name_to = chip_config.name_by_phone(phone, who)
    sent = []
    for i, (path, _size) in enumerate(files):
        ok = await send_signal_file(session, path, message if i == 0 else "", phone, kind="file")
        base = os.path.basename(path)
        if ok is None:
            return (f"{name_to}: {base} — Signal gave no answer, delivery UNKNOWN"
                    + (f" (already sent: {', '.join(sent)})" if sent else "")
                    + ". Say so plainly; do not send it again.")
        if not ok:
            return (f"Not sent: Signal refused {base} to {name_to}"
                    + (f" (already sent: {', '.join(sent)})" if sent else "") + ".")
        sent.append(base)
    print(f"📎 msg_user_file → {phone[-4:]}: {', '.join(sent)}")
    if phone == sender:
        return (f"Sent to {name_to}: {', '.join(sent)}, with your message as its caption. That "
                f"message is the whole reply: end the turn with no text (anything you write "
                f"would reach them as a second message).")
    return (f"Sent to {name_to}: {', '.join(sent)}, with your message as its caption. Confirm in "
            f"one short line; don't repeat the message.")

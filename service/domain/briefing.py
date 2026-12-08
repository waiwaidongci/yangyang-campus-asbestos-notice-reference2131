"""Assemble two-slot gate/visitor briefs from verbatim notice quotations.

A brief never rewrites a notice: every slot keeps the document's stored
``heading`` and ``quotation`` exactly as published.  A single structural
``gate`` label on each notice distinguishes the east exception, the north
closure used for guard verification and the west detour used for visitor
routing.  Two notices that repeat the same building and corridor collapse to
one slot, so synonym restatements can never fill both slots.
"""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import audiences, desk, index, releases

BRIEF_LIMIT = 2
PURPOSES = ("guard", "visitor")
GATES = ("east", "north", "west")
# The remaining slot after a mandatory east exception follows the brief's aim.
PURPOSE_GATE = {"guard": "north", "visitor": "west"}


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS gate_briefs (
        id TEXT PRIMARY KEY, shelf TEXT NOT NULL REFERENCES live_shelf(id),
        actor TEXT NOT NULL, file TEXT NOT NULL, gate TEXT, purpose TEXT NOT NULL,
        turn INTEGER NOT NULL, proof TEXT NOT NULL, turn_proof TEXT NOT NULL, brief TEXT NOT NULL,
        UNIQUE(shelf,actor,gate,purpose,turn)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS brief_copies (
        id TEXT PRIMARY KEY, brief TEXT NOT NULL REFERENCES gate_briefs(id),
        status TEXT NOT NULL CHECK(status IN ('issued','withdrawn')),
        proof TEXT NOT NULL, receipt TEXT NOT NULL
    )""")


def _brief_request(raw):
    releases.fields(raw, ("file", "actor", "turn", "brief", "purpose"), ("gate",))
    if raw["purpose"] not in PURPOSES:
        raise ValueError("purpose must be one of " + ", ".join(PURPOSES))
    gate = raw.get("gate")
    if gate is not None and gate not in GATES:
        raise ValueError("gate must be one of " + ", ".join(GATES))
    turn = releases.integer(raw["turn"], 1)
    return {"file": releases.key(raw["file"]), "actor": releases.key(raw["actor"]),
            "turn": turn, "brief": releases.key(raw["brief"]),
            "purpose": raw["purpose"], "gate": gate}


def _saved_turn(db, request):
    """Reload a saved question and re-check it against the live edition."""
    file = desk.own_file(db, request["file"], request["actor"])
    saved = desk._turn(db, file, request["turn"])
    question = json.loads(saved["request"])
    current = index.answer(db, desk._request(file, question))
    if not current["decision"]["issuable"]:
        raise ServiceError(409, "review_required", "The saved question is not currently issuable")
    if current["proof"] != saved["proof"]:
        raise ServiceError(410, "brief_stale", "Re-ask the question; the proof no longer matches the live edition")
    return file, saved, current, question


def _zone_records(db, file, question, current):
    """All visible notices for the decided zone; the answer itself folds synonyms away."""
    shelf = releases.head(db, file["shelf"])
    reader = audiences.require(db, shelf, file["actor"], file["channel"])
    visible, _, _ = index.candidates(db, shelf, reader, question)
    decision = current["decision"]
    return [record for _, record in visible
            if (record["payload"]["building"], record["payload"]["zone_id"])
            == (decision["building"], decision["zone"])]


def _dedupe(records):
    """Collapse synonym restatements of the same gate/building/corridor to one slot."""
    winners = {}
    for record in records:
        payload = record["payload"]
        gate = payload.get("gate")
        if gate is None:
            continue
        lineage = (gate, payload["building"], payload["zone_id"])
        prior = winners.get(lineage)
        if prior is None or payload["notice_number"] > prior["payload"]["notice_number"]:
            winners[lineage] = record
    return sorted(winners.values(), key=lambda item: (
        GATES.index(item["payload"]["gate"]), -item["payload"]["notice_number"], item["document"]))


def _pick(records, gate, purpose):
    by_gate = {}
    for record in _dedupe(records):
        by_gate.setdefault(record["payload"]["gate"], []).append(record)
    wanted = [gate] if gate else []
    wanted.append(PURPOSE_GATE[purpose])
    selected = []
    for label in wanted:
        if label not in by_gate:
            if label == "east":
                raise ServiceError(422, "east_exception_missing",
                                   "An east-gate inquiry must carry the east exception notice")
            continue
        chosen = by_gate[label][0]
        if chosen not in selected:
            selected.append(chosen)
    return selected[:BRIEF_LIMIT]


def _excerpt(record):
    # Verbatim only: the stored heading and quotation pass through untouched.
    payload = record["payload"]
    return {"document": record["document"], "gate": payload["gate"],
            "building": payload["building"], "zone": payload["zone_id"],
            "heading": payload["heading"], "quotation": payload["quotation"]}


def prepare(db, raw):
    request = _brief_request(raw)
    file, saved, current, question = _saved_turn(db, request)
    zone_records = _zone_records(db, file, question, current)
    if request["gate"] == "east" and not any(
            record["payload"].get("gate") == "east" for record in zone_records):
        raise ServiceError(422, "east_exception_missing",
                           "An east-gate inquiry must carry the east exception notice")
    selected = _pick(zone_records, request["gate"], request["purpose"])
    if not selected:
        raise ServiceError(409, "brief_unavailable", "No gate notice supports this brief")
    excerpts = [_excerpt(record) for record in selected]
    brief = {"id": request["brief"], "file": file["id"], "turn": request["turn"],
             "gate": request["gate"], "purpose": request["purpose"],
             "edition": current["edition"], "profile_epoch": current["profile_epoch"],
             "excerpts": excerpts}
    brief["proof"] = payload_hash(brief)
    known = db.execute("SELECT * FROM gate_briefs WHERE id=?", (request["brief"],)).fetchone()
    if known:
        stored = json.loads(known["brief"])
        if (known["shelf"], known["actor"], known["gate"], known["purpose"], known["turn"]) != (
                file["shelf"], request["actor"], request["gate"], request["purpose"], request["turn"]):
            raise ServiceError(409, "brief_conflict", "Brief identifier already reserved elsewhere")
        if stored["proof"] != brief["proof"]:
            raise ServiceError(410, "brief_stale", "The stored brief no longer matches the live edition")
        return {"brief": request["brief"], "replayed": True, "excerpts": stored["excerpts"],
                "proof": stored["proof"]}
    db.execute("INSERT INTO gate_briefs VALUES(?,?,?,?,?,?,?,?,?,?)",
               (request["brief"], file["shelf"], request["actor"], file["id"], request["gate"],
                request["purpose"], request["turn"], brief["proof"], saved["proof"], encode(brief)))
    return {"brief": request["brief"], "replayed": False, "excerpts": excerpts, "proof": brief["proof"]}


def _brief_row(db, brief_id, actor=None):
    row = db.execute("SELECT * FROM gate_briefs WHERE id=?", (releases.key(brief_id),)).fetchone()
    if row is None:
        raise ServiceError(404, "brief_unknown", "The brief has not been prepared")
    if actor is not None and releases.key(actor) != row["actor"]:
        raise ServiceError(404, "brief_unknown", "The brief belongs to another reader")
    return row


def issue(db, data):
    releases.fields(data, ("brief", "actor", "copy"))
    copy_id = releases.key(data["copy"])
    row = _brief_row(db, data["brief"], data["actor"])
    existing = db.execute("SELECT * FROM brief_copies WHERE id=?", (copy_id,)).fetchone()
    if existing:
        if existing["brief"] != row["id"]:
            raise ServiceError(409, "copy_conflict", "Copy identifier already reserved for another brief")
        if existing["status"] == "withdrawn":
            raise ServiceError(410, "copy_withdrawn", "This brief copy has been withdrawn")
        return {"copy": copy_id, "brief": row["id"], "status": "issued", "replayed": True,
                "receipt": existing["receipt"]}
    # Re-verify the bound proofs against the live edition before issuing.
    request = {"file": row["file"], "actor": row["actor"], "turn": row["turn"], "brief": row["id"],
               "purpose": row["purpose"], "gate": row["gate"]}
    _, _, current, _ = _saved_turn(db, request)
    if current["proof"] != row["turn_proof"] or not current["decision"]["issuable"]:
        raise ServiceError(410, "brief_stale", "The bound proof no longer matches the live edition")
    receipt = payload_hash({"copy": copy_id, "brief": row["id"], "proof": row["proof"]})
    db.execute("INSERT INTO brief_copies VALUES(?,?,'issued',?,?)",
               (copy_id, row["id"], row["proof"], receipt))
    return {"copy": copy_id, "brief": row["id"], "status": "issued", "replayed": False, "receipt": receipt}


def withdraw(db, data):
    releases.fields(data, ("brief", "actor", "copy"))
    row = _brief_row(db, data["brief"], data["actor"])
    copy_id = releases.key(data["copy"])
    copy = db.execute("SELECT * FROM brief_copies WHERE id=? AND brief=?",
                      (copy_id, row["id"])).fetchone()
    if copy is None:
        raise ServiceError(404, "copy_unknown", "This brief copy is unavailable")
    changed = copy["status"] != "withdrawn"
    db.execute("UPDATE brief_copies SET status='withdrawn' WHERE id=?", (copy_id,))
    return {"copy": copy_id, "brief": row["id"], "status": "withdrawn", "changed": changed}


def read_copy(db, data):
    """Read back where an issued copy went and the exact excerpts it carries."""
    releases.fields(data, ("copy",))
    copy_id = releases.key(data["copy"])
    copy = db.execute("SELECT * FROM brief_copies WHERE id=?", (copy_id,)).fetchone()
    if copy is None:
        raise ServiceError(404, "copy_unknown", "This brief copy is unavailable")
    row = db.execute("SELECT * FROM gate_briefs WHERE id=?", (copy["brief"],)).fetchone()
    brief = json.loads(row["brief"])
    return {"copy": copy_id, "brief": row["id"], "status": copy["status"],
            "gate": row["gate"], "purpose": row["purpose"], "edition": brief["edition"],
            "receipt": copy["receipt"], "excerpts": brief["excerpts"]}

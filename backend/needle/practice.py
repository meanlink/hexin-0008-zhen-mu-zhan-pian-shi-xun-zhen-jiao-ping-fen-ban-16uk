import hashlib
import json
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException

from infra.auth import access
from infra.db import tx
from needle.boundary import Boundary
from needle.ledger import felt, reference_rows, slip, stitch
from needle.measurements import PracticeInput, SwapInput, VerificationInput

router = APIRouter(prefix="/practice")

SLIP_COLUMNS = ("felt_code", "ordinal", "score", "assignment", "issued_by", "state",
                "followup_felt", "followup_ordinal", "verified_at", "verified_by",
                "original_followup_felt", "original_followup_ordinal")


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def slip_view(row):
    """Stable JSON shape used both for live responses and idempotent replays."""
    view = {name: row[name] for name in SLIP_COLUMNS}
    view["verified_at"] = _iso(view["verified_at"])
    return view


def capture_baseline(rows):
    return json.dumps(rows, ensure_ascii=False, sort_keys=True)


def load_baseline(row):
    if not row.get("verify_baseline"):
        return None
    return Boundary(json.loads(row["verify_baseline"]))


def record_verification(db, row, followup_felt, followup_ordinal, score, source, actor, swap_key=None):
    seq = db.one("SELECT COALESCE(MAX(seq),0)+1 AS seq FROM practice_verifications WHERE felt_code=%s AND ordinal=%s",
                 (row["felt_code"], row["ordinal"]))["seq"]
    db.execute("""INSERT INTO practice_verifications
                  (event_id,felt_code,ordinal,seq,followup_felt,followup_ordinal,score,source,swap_key,actor)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
               (uuid4().hex, row["felt_code"], row["ordinal"], seq, followup_felt,
                followup_ordinal, score, source, swap_key, actor))


def incoming_check(db, receiving, incoming_felt, incoming_ordinal, model, counterpart):
    """Re-judge a swapped-in needle under the receiving slip's original rules."""
    if incoming_felt == receiving["code"]:
        raise HTTPException(409, "复练针不能来自原毡片")
    source = felt(db, incoming_felt)
    if source["cohort"] != "exercise" or source["pattern"] != receiving["pattern"]:
        raise HTTPException(409, "复练针须来自同线型练习毡")
    holder = db.one("SELECT felt_code,ordinal FROM practice_slips WHERE followup_felt=%s AND followup_ordinal=%s",
                    (source["code"], incoming_ordinal))
    if holder and (holder["felt_code"], holder["ordinal"]) != counterpart:
        raise HTTPException(409, "换来的复练针已被其他复练签占用")
    row = stitch(db, source["code"], incoming_ordinal)
    if model is None:
        raise HTTPException(409, "缺少首次核销时的基准，不能换针")
    judge = model.judge(row, source["nominal_mm"])
    if judge["disposition"] != "usual":
        raise HTTPException(409, "换来的复练针未落在首次核销基准以内")
    return row, float(judge["score"])


@router.get("")
def queue(user=Depends(access())):
    with tx() as db:
        return db.all("""SELECT p.felt_code,p.ordinal,p.score,p.assignment,p.issued_by,p.state,
                                p.followup_felt,p.followup_ordinal,p.verified_at,p.verified_by,
                                p.original_followup_felt,p.original_followup_ordinal,
                                f.lesson,f.pattern
                         FROM practice_slips p JOIN felts f ON p.felt_code=f.code
                         ORDER BY p.state,p.felt_code,p.ordinal""")


@router.post("", status_code=201)
def issue(body: PracticeInput, user=Depends(access("admin"))):
    with tx() as db:
        strip = felt(db, body.felt_code)
        row = stitch(db, body.felt_code, body.ordinal, lock=True)
        if strip["cohort"] != "exercise":
            raise HTTPException(409, "只为练习毡开复练签")
        if row["label"] == "transition":
            raise HTTPException(409, "容许过渡针已登记，不能列为返练")
        if slip(db, body.felt_code, body.ordinal):
            raise HTTPException(409, "此针已有复练签")
        judge = Boundary(reference_rows(db, strip["pattern"])).judge(row, strip["nominal_mm"])
        if judge["disposition"] != "candidate":
            raise HTTPException(409, "该针处于基准边界内")
        db.execute("""INSERT INTO practice_slips(felt_code,ordinal,score,assignment,issued_by,state)
                      VALUES (%s,%s,%s,%s,%s,'assigned')""",
                   (body.felt_code, body.ordinal, judge["score"], body.assignment, user["email"]))
        return slip_view(slip(db, body.felt_code, body.ordinal))


@router.post("/{felt_code}/{ordinal}/verify")
def verify(felt_code: str, ordinal: int, body: VerificationInput, user=Depends(access("admin"))):
    with tx() as db:
        pending = slip(db, felt_code, ordinal, lock=True)
        if not pending:
            raise HTTPException(404, "找不到复练签")
        if pending["state"] != "assigned":
            raise HTTPException(409, "此复练签已经核销")
        original = felt(db, felt_code)
        followup = felt(db, body.followup_felt)
        if followup["code"] == original["code"] or followup["cohort"] != "exercise" or followup["pattern"] != original["pattern"]:
            raise HTTPException(409, "复练需提交另一块同线型练习毡")
        row = stitch(db, followup["code"], body.followup_ordinal, lock=True)
        if db.one("SELECT ordinal FROM practice_slips WHERE followup_felt=%s AND followup_ordinal=%s",
                  (followup["code"], body.followup_ordinal)):
            raise HTTPException(409, "该复练针已用于核销")
        baseline_rows = reference_rows(db, followup["pattern"])
        judge = Boundary(baseline_rows).judge(row, followup["nominal_mm"])
        if judge["disposition"] != "usual":
            raise HTTPException(409, "复练针须落在基准边界内并且没有过渡豁免")
        db.execute("""UPDATE practice_slips SET state='verified',followup_felt=%s,followup_ordinal=%s,
                      verified_at=CURRENT_TIMESTAMP,verified_by=%s,verify_baseline=%s,
                      original_followup_felt=%s,original_followup_ordinal=%s
                      WHERE felt_code=%s AND ordinal=%s""",
                   (followup["code"], row["ordinal"], user["email"],
                    capture_baseline(baseline_rows), followup["code"], row["ordinal"],
                    felt_code, ordinal))
        record_verification(db, {"felt_code": felt_code, "ordinal": ordinal},
                            followup["code"], row["ordinal"], float(judge["score"]),
                            "verify", user["email"])
        return slip_view(slip(db, felt_code, ordinal))


@router.get("/{felt_code}/{ordinal}/history")
def history(felt_code: str, ordinal: int, user=Depends(access())):
    with tx() as db:
        if not slip(db, felt_code, ordinal):
            raise HTTPException(404, "找不到复练签")
        return db.all("""SELECT event_id,felt_code,ordinal,seq,followup_felt,followup_ordinal,
                                score,source,swap_key,actor,occurred_at
                         FROM practice_verifications
                         WHERE felt_code=%s AND ordinal=%s ORDER BY seq""",
                      (felt_code, ordinal))


def fingerprint(body):
    payload = {"slips": sorted(({"felt_code": leg.felt_code, "ordinal": leg.ordinal,
                                 "expected_followup_felt": leg.expected_followup_felt,
                                 "expected_followup_ordinal": leg.expected_followup_ordinal}
                                for leg in body.slips), key=lambda item: (item["felt_code"], item["ordinal"]))}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@router.post("/swap")
def swap(body: SwapInput, user=Depends(access("admin"))):
    if (body.slips[0].felt_code, body.slips[0].ordinal) == (body.slips[1].felt_code, body.slips[1].ordinal):
        raise HTTPException(422, "换针须提交两张不同的复练签")
    mark = fingerprint(body)
    try:
        return perform_swap(body, user, mark)
    except Exception as error:
        if not integrity_error(error):
            raise
        replay = duplicate_key(error)
    with tx() as db:
        stored = db.one("SELECT * FROM practice_swaps WHERE request_key=%s", (body.request_key,))
    if replay and stored and stored["fingerprint"] == mark and stored["status"] == "committed":
        return json.loads(stored["result_json"])
    if replay and stored:
        raise HTTPException(409, "该换针请求编号已用于另一笔换针")
    raise HTTPException(409, "换针撞上并发占用，请刷新后重试")


def perform_swap(body, user, mark):
    with tx() as db:
        db.execute("""INSERT INTO practice_swaps(request_key,status,fingerprint,requested_by)
                      VALUES (%s,'pending',%s,%s)""", (body.request_key, mark, user["email"]))
        legs = sorted(body.slips, key=lambda leg: (leg.felt_code, leg.ordinal))
        left, right = legs
        rows = {}
        for leg in legs:
            row = slip(db, leg.felt_code, leg.ordinal, lock=True)
            if not row:
                raise HTTPException(404, "找不到复练签")
            if row["state"] != "verified":
                raise HTTPException(409, "只有已核销的复练签才能换针")
            if not row["verify_baseline"]:
                raise HTTPException(409, "缺少首次核销时的基准，不能换针")
            if row["followup_felt"] != leg.expected_followup_felt or \
                    row["followup_ordinal"] != leg.expected_followup_ordinal:
                raise HTTPException(409, "复练签配对已变化，请刷新后重试")
            rows[(leg.felt_code, leg.ordinal)] = row

        left_row = rows[(left.felt_code, left.ordinal)]
        right_row = rows[(right.felt_code, right.ordinal)]
        left_key = (left.felt_code, left.ordinal)
        right_key = (right.felt_code, right.ordinal)
        incoming = {
            left_key: (right_row["followup_felt"], right_row["followup_ordinal"]),
            right_key: (left_row["followup_felt"], left_row["followup_ordinal"]),
        }
        scores = {}
        for key, counterpart in ((left_key, right_key), (right_key, left_key)):
            receiving = felt(db, key[0])
            model = load_baseline(rows[key])
            _, score = incoming_check(db, receiving, incoming[key][0], incoming[key][1], model, counterpart)
            scores[key] = score

        # Swap in place without ever tripping the (followup_felt,followup_ordinal) unique key:
        # park the left slip as assigned (its pairing is nullable), move the right slip onto the
        # freed needle, then give the left slip the right slip's former needle.
        db.execute("""UPDATE practice_slips SET state='assigned',followup_felt=NULL,followup_ordinal=NULL
                      WHERE felt_code=%s AND ordinal=%s""", left_key)
        db.execute("""UPDATE practice_slips SET followup_felt=%s,followup_ordinal=%s
                      WHERE felt_code=%s AND ordinal=%s""",
                   (incoming[right_key][0], incoming[right_key][1], *right_key))
        db.execute("""UPDATE practice_slips SET state='verified',followup_felt=%s,followup_ordinal=%s
                      WHERE felt_code=%s AND ordinal=%s""",
                   (incoming[left_key][0], incoming[left_key][1], *left_key))

        for key in (left_key, right_key):
            record_verification(db, {"felt_code": key[0], "ordinal": key[1]},
                                incoming[key][0], incoming[key][1], scores[key],
                                "swap", user["email"], body.request_key)

        result = {"request_key": body.request_key,
                  "slips": [slip_view(slip(db, key[0], key[1])) for key in (left_key, right_key)]}
        db.execute("UPDATE practice_swaps SET status='committed',result_json=%s WHERE request_key=%s",
                   (json.dumps(result, ensure_ascii=False), body.request_key))
        return result


def integrity_error(error):
    try:
        import pymysql
        if isinstance(error, pymysql.err.IntegrityError):
            return True
    except ImportError:
        pass
    try:
        from psycopg import errors as pg_errors
        if isinstance(error, pg_errors.IntegrityError):
            return True
    except ImportError:
        pass
    return False


def duplicate_key(error):
    """True only for a duplicate practice_swaps.request_key, i.e. a retried or concurrent swap."""
    return integrity_error(error) and "practice_swaps" in str(error)

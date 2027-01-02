"""Settings page and API for the logged-in owner's business (C12; contracts.md §6.1). Saving
re-syncs only that business's voice agent and reports the result."""

import re
from datetime import date
from itertools import pairwise

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field, ValidationError, field_validator

from .. import accounts, analytics
from ..booking import service as bk
from ..booking.when import short_date, spoken_time
from ..core import config, db, tenancy
from ..core import phone as ph
from ..core import settings as cs
from .auth import confirm_failed
from .deps import current_session, get_user_conn, modules, require_bookings, require_csrf_header
from .errors import ApiError, plain_fields
from .sync import agent_available, sync_agent

router = APIRouter(dependencies=[Depends(require_csrf_header)])
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class Doctor(BaseModel):
    id: str | None = None
    name: str = Field(min_length=2, max_length=60)


class Service(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    fee: str = Field(min_length=1, max_length=40)


class Faq(BaseModel):
    q: str = Field(min_length=2, max_length=200)
    a: str = Field(min_length=1, max_length=400)


class BusinessSettingsIn(BaseModel):
    """What every business's settings have, whatever its template."""

    name: str = Field(min_length=2, max_length=80)
    city: str = Field(default="", max_length=60)
    address: str = Field(min_length=2, max_length=200)
    landmark: str = Field(default="", max_length=120)
    sessions: list[tuple[str, str]] = Field(min_length=1, max_length=4)
    closed_weekdays: list[int] = []
    faqs: list[Faq] = []
    whatsapp_numbers: list[str] = []
    voice: str = "female"
    agent_name: str = Field(default="", max_length=40)
    custom_greeting: str = Field(default="", max_length=300)

    @field_validator("sessions")
    @classmethod
    def _sessions(cls, v):
        for start, end in v:
            if not (HHMM.match(start) and HHMM.match(end)) or start >= end:
                raise ValueError(
                    f"Opening hours '{start}-{end}' must look like 10:00-14:00, start before end."
                )
        v = sorted(v)
        for (_, end), (start, _) in pairwise(v):
            if start < end:  # overlapping sessions would offer overlapping appointments
                raise ValueError(f"Opening hours overlap: one starts at {start}, before {end}.")
        return v

    @field_validator("closed_weekdays")
    @classmethod
    def _weekdays(cls, v):
        if any(d not in range(7) for d in v):
            raise ValueError("Closed days must be 0 (Monday) to 6 (Sunday).")
        return sorted(set(v))

    @field_validator("whatsapp_numbers")
    @classmethod
    def _numbers(cls, v):
        out = []
        for raw in v:
            if not raw.strip():
                continue
            n = ph.normalize(raw)
            if not n:
                raise ValueError(f"'{raw}' is not a 10-digit Indian mobile number.")
            out.append(n)
        return sorted(set(out))

    @field_validator("voice")
    @classmethod
    def _voice(cls, v):
        if v not in ("female", "male"):
            raise ValueError("Voice must be female or male.")
        return v


class SettingsIn(BusinessSettingsIn):
    """A bookings template (clinic): doctors, services, slot length, emergency text."""

    slot_min: int = Field(ge=10, le=120)
    doctors: list[Doctor] = Field(min_length=1, max_length=8)
    services: list[Service] = []
    red_flags: list[str] = []
    emergency_instruction: str = Field(min_length=10, max_length=600)


class OrdersSettingsIn(BusinessSettingsIn):
    """An orders template (wholesale): minimum order and delivery area. Products live in the
    catalogue (/api/catalog), not here."""

    min_order: str = Field(default="", max_length=60)
    delivery_area: str = Field(default="", max_length=120)


def _blocks(conn: db.Conn, s: dict) -> list[dict]:
    out = []
    for b in bk.list_blocks(conn):
        d = date.fromisoformat(b["date"])
        what = {
            "leave": "Leave",
            "holiday": "Clinic closed",
            "late_start": f"In from {spoken_time(b['end'] or '00:00')}",
            "early_close": f"Leaves at {spoken_time(b['start'] or '23:59')}",
        }.get(b["kind"], b["kind"])
        out.append(
            {
                **b,
                "label": f"{short_date(d)} · {cs.doctor_name(s, b['resource_id']) if b['resource_id'] else 'Whole clinic'} · {what}",
            }
        )
    return out


@router.get("/api/settings")
def get_settings(conn: db.Conn = Depends(get_user_conn)) -> dict:
    s = cs.load(conn)
    blocks = _blocks(conn, s) if "bookings" in modules(conn) else []
    t = tenancy.get(conn, conn.tid)
    owner_whatsapp = t["owner_whatsapp"] if t else None
    return {
        "settings": s,
        "blocks": blocks,
        "agentConfigured": agent_available(conn),
        "owner_whatsapp": owner_whatsapp,
    }


class OwnerWhatsappIn(BaseModel):
    new_whatsapp: str = Field(max_length=40)
    password: str = Field(max_length=accounts.MAX_PASSWORD)


@router.post("/api/settings/owner-whatsapp")
def update_owner_whatsapp(
    body: OwnerWhatsappIn,
    session: accounts.Session = Depends(current_session),
    conn: db.Conn = Depends(get_user_conn),
) -> dict:
    try:
        accounts.confirm_password(conn, session.user_id, body.password)
    except (accounts.WrongPassword, accounts.Locked) as e:
        raise confirm_failed(e, "password", "Password is incorrect.") from None
    norm = ph.normalize(body.new_whatsapp)
    if not norm:
        raise ApiError(
            422,
            "VALIDATION",
            "Enter a valid 10-digit Indian mobile number.",
            {"new_whatsapp": "Enter a valid 10-digit Indian mobile number."},
        )
    try:
        tenancy.update_owner_whatsapp(conn, conn.tid, norm)
    except db.Conflict:
        msg = "This WhatsApp number already belongs to another business."
        raise ApiError(409, "WHATSAPP_TAKEN", msg, {"new_whatsapp": msg}) from None
    analytics.record(conn, "owner_whatsapp_changed")
    return {"saved": True, "owner_whatsapp": norm}


SETTINGS_MODELS: dict[str, type[BaseModel]] = {
    "bookings": SettingsIn,
    "orders": OrdersSettingsIn,
}


def _save(conn: db.Conn, s: dict) -> None:
    try:
        cs.save(conn, s)
    except db.Conflict:
        message = "One of these WhatsApp numbers already belongs to another business."
        raise ApiError(409, "WHATSAPP_TAKEN", message, {"whatsapp_numbers": message}) from None


def _parse(model: type[BaseModel], raw: dict) -> BaseModel:
    try:
        return model.model_validate(raw)
    except ValidationError as e:
        fields = plain_fields(e.errors())
        detail = " ".join(dict.fromkeys(fields.values())) or "Invalid input."
        raise ApiError(422, "VALIDATION", detail, fields) from None


@router.put("/api/settings")
def save_settings(raw: dict = Body(...), conn: db.Conn = Depends(get_user_conn)) -> dict:
    """The body is the template's settings shape, chosen by its module (SETTINGS_MODELS)."""
    module = next((m for m in modules(conn) if m in SETTINGS_MODELS), None)
    if module is None:
        raise ApiError(404, "NOT_FOUND", "This page can't edit this business's settings yet.")
    if module == "orders":
        body = _parse(OrdersSettingsIn, raw)
        s = cs.load(conn)
        s.update(body.model_dump())
        s["sessions"] = [list(x) for x in body.sessions]
        _save(conn, s)
        analytics.record(conn, "settings_saved")
        return {"saved": True, "agent": sync_agent(conn.tid), "settings": s}
    body = _parse(SettingsIn, raw)
    s = cs.load(conn)
    old_ids = {d["id"] for d in s["doctors"]}
    doctors, taken = [], set()
    for d in body.doctors:
        did = (
            d.id
            if d.id and re.fullmatch(r"[a-z0-9-]{1,40}", d.id)
            else cs.doctor_slug(d.name, taken | old_ids)
        )
        if did in taken:
            raise ApiError(422, "VALIDATION", f"Two doctors share the id '{did}'.")
        taken.add(did)
        prev = cs.doctor(s, did) or {}
        doctors.append({**prev, "id": did, "name": d.name.strip()})
    today = config.now().date().isoformat()
    for gone in old_ids - taken:
        n = conn.execute(
            "SELECT COUNT(*) FROM bookings WHERE tenant_id = ? AND resource_id = ? AND date >= ?"
            " AND status IN ('booked', 'arrived')",
            (conn.tid, gone, today),
        ).fetchone()[0]
        if n:
            raise ApiError(
                422,
                "VALIDATION",
                f"{cs.doctor_name(s, gone)} has {n} upcoming booking(s). Move or cancel them before removing the doctor.",
            )
    if (
        s["slot_min"] != body.slot_min
    ):  # bookings made until now keep the length they were made with
        s["slot_changes"] = [*s.get("slot_changes", []), [db.stamp(), s["slot_min"]]]
    s.update(body.model_dump(exclude={"doctors"}))
    s["doctors"] = doctors
    s["sessions"] = [list(x) for x in body.sessions]
    s["red_flags"] = [r.strip() for r in body.red_flags if r.strip()]
    _save(conn, s)
    analytics.record(conn, "settings_saved")
    return {"saved": True, "agent": sync_agent(conn.tid), "settings": s}


class BlockIn(BaseModel):
    date: str
    doctor_id: str | None = None


@router.post("/api/settings/blocks")
def add_block(body: BlockIn, conn: db.Conn = Depends(require_bookings)) -> dict:
    s = cs.load(conn)
    try:
        d = date.fromisoformat(body.date)
    except ValueError:
        raise ApiError(422, "VALIDATION", "Pick a date.") from None
    if d < config.now().date():
        raise ApiError(422, "VALIDATION", "That date has passed.")
    if body.doctor_id and not cs.doctor(s, body.doctor_id):
        raise ApiError(422, "VALIDATION", "Unknown doctor.")
    affected = bk.affected_bookings(conn, s, d, body.doctor_id)
    bk.add_block(conn, d, "leave" if body.doctor_id else "holiday", "setup", body.doctor_id)
    note = (
        f"{len(affected)} booking(s) that day still stand; the desk shows them so staff can move them."
        if affected
        else None
    )
    return {"blocks": _blocks(conn, s), "note": note, "agent": sync_agent(conn.tid)}


@router.delete("/api/settings/blocks/{block_id}")
def delete_block(block_id: int, conn: db.Conn = Depends(require_bookings)) -> dict:
    if not bk.remove_block(conn, block_id):
        raise ApiError(404, "NOT_FOUND", "That leave or holiday was already removed.")
    s = cs.load(conn)
    return {"blocks": _blocks(conn, s), "agent": sync_agent(conn.tid)}

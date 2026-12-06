"""Version-vector comparison and conflict persistence for offline special-request edits."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from typing import Mapping
from sqlalchemy import text

class VectorRelation(Enum): SAME="same"; OLDER="older"; NEWER="newer"; CLASH="clash"

def compare_vectors(stored: Mapping[str,int], incoming: Mapping[str,int]) -> VectorRelation:
    keys = set(stored) | set(incoming)
    left = [stored.get(k,0) for k in keys]; right = [incoming.get(k,0) for k in keys]
    if left == right: return VectorRelation.SAME
    left_le = all(a <= b for a,b in zip(left,right)); right_le = all(a >= b for a,b in zip(left,right))
    if left_le: return VectorRelation.NEWER
    if right_le: return VectorRelation.OLDER
    return VectorRelation.CLASH

@dataclass(frozen=True)
class EditResult:
    outcome: str
    version: dict[str,int]
    clash_id: int | None = None

class InvalidVersion(Exception): pass

class VersionVectorService:
    """Storage-agnostic vector rules; caller serializes per-reservation updates."""
    def apply(self, stored_text: str, stored_version: dict[str,int], text_value: str,
              machine: str, based_on: dict[str,int]) -> EditResult:
        if not machine.strip() or any(not isinstance(v,int) or isinstance(v,bool) or v < 0 for v in based_on.values()):
            raise InvalidVersion("machine and non-negative integer counters are required")
        if based_on.get(machine,0) > stored_version.get(machine,0):
            raise InvalidVersion("a machine cannot claim its own unmade counter")
        relation = compare_vectors(stored_version,based_on)
        if relation == VectorRelation.SAME:
            next_version = dict(stored_version); next_version[machine] = next_version.get(machine,0)+1
            return EditResult("Applied",next_version)
        if relation == VectorRelation.OLDER:
            if text_value == stored_text: return EditResult("Applied",dict(stored_version))
            return EditResult("VersionStale",dict(stored_version))
        if relation == VectorRelation.NEWER:
            merged = {k:max(stored_version.get(k,0),based_on.get(k,0)) for k in set(stored_version)|set(based_on)}
            merged[machine] = merged.get(machine,0)+1
            return EditResult("Applied",merged)
        return EditResult("EditClash",dict(stored_version))

class PostgresVersionStore:
    def __init__(self, session): self.session=session
    def update_special_request(self, reservation_id, text_value, machine, based_on):
        row=self.session.execute(text("SELECT special_request,version FROM reservations WHERE id=:id FOR UPDATE"),{"id":reservation_id}).mappings().first()
        if row is None: return None
        stored_version=dict(row["version"] or {})
        result=VersionVectorService().apply(row["special_request"] or "",stored_version,text_value,machine,based_on)
        if result.outcome=="EditClash":
            self.session.execute(text("INSERT INTO clashes(reservation_id,machine,text,stored_text,based_on,stored_version) VALUES (:id,:machine,:text,:stored_text,CAST(:based AS jsonb),CAST(:stored AS jsonb)) ON CONFLICT DO NOTHING"),{"id":reservation_id,"machine":machine,"text":text_value,"stored_text":row["special_request"] or "","based":__import__('json').dumps(based_on),"stored":__import__('json').dumps(stored_version)})
        elif result.outcome=="Applied":
            self.session.execute(text("UPDATE reservations SET special_request=:text,version=CAST(:version AS jsonb) WHERE id=:id"),{"id":reservation_id,"text":text_value,"version":__import__('json').dumps(result.version)})
        return result

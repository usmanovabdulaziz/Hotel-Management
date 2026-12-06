"""Small stdlib-only equivalent of the three import-linter boundary checks."""
from __future__ import annotations
import ast
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

def imports_from(path: Path) -> set[str]:
    tree=ast.parse(path.read_text(encoding="utf-8"),filename=str(path))
    found=set()
    for node in ast.walk(tree):
        if isinstance(node,ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node,ast.ImportFrom) and node.module:
            found.add(node.module)
    return found

modules={}
for path in (ROOT/"hotel_booking").rglob("*.py"):
    rel=path.relative_to(ROOT).with_suffix("")
    parts=list(rel.parts)
    if parts[-1]=="__init__": parts.pop()
    module=".".join(parts)
    modules[module]=(path,imports_from(path))

errors=[]
for module,(path,imports) in modules.items():
    if module=="hotel_booking.reservations" or module.startswith("hotel_booking.reservations."):
        for target in imports:
            if target.startswith(("hotel_booking.rooms.internal","hotel_booking.payments.internal","hotel_booking.notifications.internal")):
                errors.append(f"Reservations imports forbidden adapter {target} ({path})")
    if module=="hotel_booking.rooms" or module.startswith("hotel_booking.rooms."):
        for target in imports:
            if target.startswith(("hotel_booking.reservations","hotel_booking.payments","hotel_booking.notifications")):
                errors.append(f"Rooms imports another module {target} ({path})")
    if module.startswith(("hotel_booking.payments","hotel_booking.notifications")):
        for target in imports:
            if target.startswith("hotel_booking.reservations"):
                errors.append(f"Payments/Notifications imports Reservations {target} ({path})")
if errors:
    print("FAILED")
    print("\n".join(errors))
    raise SystemExit(1)
print("3 architecture boundaries KEPT")

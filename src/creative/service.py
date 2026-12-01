"""
Creative Studio orchestration: plan → scene → layout → render → Brand Check.

Kept free of Flask so it can be exercised directly in tests. Charging happens
in the route layer, after success, like every other feature in the app.
"""
from __future__ import annotations

import io
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

from . import compliance, imagegen, planner
from .brand import FORMATS, compile_spec
from .layout import aspect_for, build_layout, canvas_for
from .render import render, thumbnail
from ..storage.creative import CreativeStore

COPY_FIELDS = ("headline", "subheadline", "offer", "cta")

# Plans live server-side so the browser can't vouch for copy the AI wrote:
# only fields the user actually edits are added to the facts they stated.
_plans: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_plans_lock = threading.Lock()
_PLAN_TTL = 3600


def remember_plan(user_id: str, data: Dict[str, Any]) -> str:
    pid = "pl_" + uuid.uuid4().hex[:12]
    now = time.time()
    with _plans_lock:
        for k in [k for k, (t, _) in _plans.items() if now - t > _PLAN_TTL]:
            _plans.pop(k, None)
        _plans[pid] = (now, dict(data, user_id=user_id))
    return pid


def recall_plan(pid: str, user_id: str) -> Optional[Dict[str, Any]]:
    with _plans_lock:
        hit = _plans.get(pid)
    if not hit or hit[1].get("user_id") != user_id or time.time() - hit[0] > _PLAN_TTL:
        return None
    return hit[1]


def spec_for(brand: Dict[str, Any]) -> Dict[str, Any]:
    return compile_spec(brand["data"], brand["assets"])


def apply_edits(brief: Dict[str, Any], facts: List[str], edits: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Fold user-typed edits into the brief. What the user types is, by
    definition, something they stated — so it joins the facts."""
    b, f = dict(brief), list(facts)
    for k in COPY_FIELDS:
        if k in (edits or {}):
            v = str(edits[k] or "").strip()[:140]
            if v != (b.get(k) or ""):
                b[k] = v
                if v:
                    f.append(v)
    if (edits or {}).get("layout_preset") in planner.PRESETS:
        b["layout_preset"] = edits["layout_preset"]
    return b, f


def refresh_disclaimer(brief: Dict[str, Any], spec: Dict[str, Any]) -> None:
    commercial = compliance.needs_disclaimer([brief.get("offer", ""), brief.get("headline", ""),
                                              brief.get("subheadline", "")])
    brief["disclaimer"] = " ".join(d["text"] for d in spec["disclaimers"]
                                   if d["applies_to"] == "all" or commercial)


def _vehicle(spec: Dict[str, Any], vehicle_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not vehicle_id:
        return None
    return next((v for v in spec["assets"]["vehicles"] if v["id"] == vehicle_id), None)


def _outlet(spec: Dict[str, Any], outlet_id: Optional[str]) -> Optional[Dict[str, Any]]:
    outs = spec["outlets"]
    if outlet_id == "none":
        return None
    return next((o for o in outs if o["id"] == outlet_id), outs[0] if outs else None)


def new_scene(brief: Dict[str, Any], spec: Dict[str, Any], has_vehicle: bool) -> bytes:
    cv = canvas_for(brief["format"])
    prompt = brief.get("scene_prompt") or planner.scene_prompt(brief, spec, has_vehicle)
    return imagegen.generate_scene(prompt, aspect_for(cv["w"], cv["h"]))


def edit_scene(scene: bytes, instruction: str, fmt: str) -> bytes:
    cv = canvas_for(fmt)
    return imagegen.edit_scene(scene, planner.edit_prompt(instruction), aspect_for(cv["w"], cv["h"]))


def render_version(store: CreativeStore, user_id: str, cr: Dict[str, Any], brand: Dict[str, Any], *,
                   brief: Dict[str, Any], facts: List[str], fmt: str, outlet_id: Optional[str],
                   vehicle_id: Optional[str], op: str, tokens: int) -> Dict[str, Any]:
    spec = spec_for(brand)
    b = dict(brief, format=fmt if fmt in FORMATS else brief.get("format", "ig_square"))
    refresh_disclaimer(b, spec)
    veh = _vehicle(spec, vehicle_id)
    outlet = _outlet(spec, outlet_id)
    dealer = spec["assets"]["dealer_logos"][0]["id"] if spec["assets"]["dealer_logos"] else None
    oem = spec["assets"]["oem_logos"][0]["id"] if spec["assets"]["oem_logos"] else None
    doc = build_layout(b, spec, outlet, dealer, oem, veh)
    png, measured = render(doc, store.scene_bytes(cr), lambda aid: store.asset_bytes(aid, user_id))
    report = compliance.run(doc, measured, spec, b, facts)
    if not cr.get("scene_ok"):
        report["checks"].insert(0, {"id": "scene", "label": "AI scene", "status": "unable_to_verify",
                                    "critical": False, "fixable": True,
                                    "detail": "The AI background couldn't be generated, so a brand-colour "
                                              "background was used. Use “New scene” to try again."})
    b["vehicle_id"] = veh["id"] if veh else None
    return store.add_version(cr["id"], user_id, fmt=b["format"], outlet_id=(outlet or {}).get("id", ""),
                             op=op, png=png, thumb=thumbnail(png), layout=doc, brief=b,
                             report=report, tokens=tokens)


def validate_upload(data: bytes, max_mb: int = 10) -> Tuple[bytes, int, int, bool]:
    """Images only. Returns (png, w, h, has_transparency)."""
    if len(data) > max_mb * 1024 * 1024:
        raise ValueError(f"That file is over {max_mb} MB.")
    try:
        im = Image.open(io.BytesIO(data))
        im.verify()
        im = Image.open(io.BytesIO(data))
    except Exception:
        raise ValueError("That isn't an image we can read. Use PNG, JPG or WEBP.")
    if im.format not in ("PNG", "JPEG", "WEBP"):
        raise ValueError("Use a PNG, JPG or WEBP image.")
    if min(im.size) < 40 or max(im.size) > 6000:
        raise ValueError("Image must be between 40 and 6000 pixels on each side.")
    im = im.convert("RGBA")
    alpha = im.getchannel("A").getextrema()
    has_alpha = alpha[0] < 250
    if has_alpha:                                   # trim empty transparent margins
        bbox = im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
        if bbox:
            im = im.crop(bbox)
    out = io.BytesIO()
    im.save(out, format="PNG", optimize=True)
    return out.getvalue(), im.width, im.height, has_alpha

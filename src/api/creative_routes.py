"""
Creative Studio + Brand Kit.

  GET  /creative-studio  /brand-kit                     pages
  GET  /api/creative/brands                             list (POST creates)
  PUT  /api/creative/brands/<id>   DELETE ...            edit / remove
  POST /api/creative/brands/<id>/assets                  upload a logo or vehicle photo
  GET  /api/creative/assets/<id>   DELETE ...            view / remove an asset
  POST /api/creative/plan                                brief + Fact Lock (free)
  POST /api/creative/generate                            AI scene + render  (creative_new)
  POST /api/creative/<id>/render                         words/format/outlet (creative_render)
  POST /api/creative/<id>/pack                           many formats/outlets (creative_render each)
  POST /api/creative/<id>/scene                          AI scene edit / new scene (creative_scene)
  GET  /api/creative  /api/creative/<id>   DELETE ...    library
  GET  /api/creative/version/<vid>/image?fmt=png|jpg&dl=1&override=<reason>
"""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, redirect, render_template, request, send_file, url_for
import io

from ..auth import current_user, get_users
from ..core.tokens import cost as token_cost
from ..core.usage import set_usage_kind, set_usage_user
from ..creative import planner, service
from ..creative.brand import FORMATS, clean_profile, default_profile
from ..creative.imagegen import SceneError
from ..creative.render import export
from ..storage.creative import ASSET_KINDS, get_creative_store
from ..storage.wallet import charge_user, sufficient

logger = logging.getLogger(__name__)
creative_bp = Blueprint("creative", __name__)


@creative_bp.before_request
def _login():
    u = current_user()
    if u:
        set_usage_user(u["id"])
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Authentication required"}), 401
    return redirect(url_for("auth.login_page", next=request.path))


def _uid() -> str:
    return current_user()["id"]


def _price(key: str, default: int) -> int:
    v = token_cost(key)
    return default if v is None else int(v)


def _need(n: int):
    user = current_user()
    if n and not sufficient(user, n):
        bal = get_users().balance(user)
        return jsonify({"error": "insufficient_tokens", "required": n, "available": bal,
                        "message": f"This needs {n} tokens; you have {bal}. Please add credits."}), 402
    return None


def _charge(n: int, note: str):
    return charge_user(current_user(), n, "creative", note) if n else get_users().balance(current_user())


def _brand(bid: str):
    return get_creative_store().brand(bid, _uid()) if bid else None


def _view_version(v):
    return {k: v[k] for k in ("id", "version", "format", "outlet_id", "op", "tokens", "created_at", "report", "brief")} | {
        "image": f"/api/creative/version/{v['id']}/image", "thumb": f"/api/creative/version/{v['id']}/image?thumb=1",
        "format_label": FORMATS.get(v["format"], {}).get("label", v["format"])}


# ------------------------------------------------------------------- pages
@creative_bp.get("/creative-studio")
def studio_page():
    return render_template("creative_studio.html", formats=FORMATS, langs=planner.LANGS,
                           prices={"new": _price("creative_new", 40), "scene": _price("creative_scene", 25),
                                   "render": _price("creative_render", 5)})


@creative_bp.get("/brand-kit")
def brand_page():
    return render_template("brand_kit.html")


# ------------------------------------------------------------------ brands
@creative_bp.get("/api/creative/brands")
def brands():
    out = []
    for b in get_creative_store().brands(_uid()):
        spec = service.spec_for(b)
        out.append({"id": b["id"], "name": b["name"], "data": clean_profile(b["data"]),
                    "assets": [{k: a[k] for k in ("id", "kind", "label", "w", "h", "has_alpha")}
                               | {"url": f"/api/creative/assets/{a['id']}"} for a in b["assets"]],
                    "logo_mode": spec["logo_mode"], "warnings": spec["warnings"]})
    return jsonify({"items": out})


@creative_bp.post("/api/creative/brands")
def brand_create():
    data = request.get_json(silent=True) or {}
    prof = clean_profile({**default_profile(), **data})
    if len(get_creative_store().brands(_uid())) >= 20:
        return jsonify({"error": "You can keep up to 20 brands."}), 400
    bid = get_creative_store().save_brand(_uid(), prof)
    return jsonify({"id": bid}), 201


@creative_bp.put("/api/creative/brands/<bid>")
def brand_update(bid):
    if not _brand(bid):
        return jsonify({"error": "Brand not found"}), 404
    get_creative_store().save_brand(_uid(), clean_profile(request.get_json(silent=True) or {}), bid)
    return jsonify({"ok": True})


@creative_bp.delete("/api/creative/brands/<bid>")
def brand_delete(bid):
    ok = get_creative_store().delete_brand(bid, _uid())
    return (jsonify({"ok": True}) if ok else (jsonify({"error": "Brand not found"}), 404))


@creative_bp.post("/api/creative/brands/<bid>/assets")
def asset_upload(bid):
    if not _brand(bid):
        return jsonify({"error": "Brand not found"}), 404
    kind = request.form.get("kind", "")
    f = request.files.get("file")
    if kind not in ASSET_KINDS or not f:
        return jsonify({"error": "Choose what this file is and attach an image."}), 400
    try:
        png, w, h, alpha = service.validate_upload(f.read())
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    label = (request.form.get("label") or "").strip() or {"dealer_logo": "Dealer logo", "oem_logo": "Brand logo",
                                                          "vehicle": "Vehicle"}[kind]
    a = get_creative_store().add_asset(_uid(), bid, kind, label, png, w, h, alpha)
    note = None
    if kind == "vehicle" and not alpha:
        note = ("This photo has a background, so it will be shown in a neat frame. "
                "Upload a transparent PNG cut-out to place the car straight into the scene.")
    return jsonify({"id": a["id"], "has_alpha": alpha, "note": note}), 201


@creative_bp.get("/api/creative/assets/<aid>")
def asset_file(aid):
    data = get_creative_store().asset_bytes(aid, _uid())
    if not data:
        return jsonify({"error": "Not found"}), 404
    return send_file(io.BytesIO(data), mimetype="image/png", max_age=300)


@creative_bp.delete("/api/creative/assets/<aid>")
def asset_delete(aid):
    ok = get_creative_store().delete_asset(aid, _uid())
    return (jsonify({"ok": True}) if ok else (jsonify({"error": "Not found"}), 404))


# -------------------------------------------------------------------- plan
@creative_bp.post("/api/creative/plan")
def plan():
    d = request.get_json(silent=True) or {}
    msg = (d.get("message") or "").strip()
    brand = _brand(d.get("brand_id", ""))
    if not brand:
        return jsonify({"error": "Choose a brand first — set one up in Brand Kit."}), 400
    if len(msg) < 4:
        return jsonify({"error": "Describe the post you want, e.g. “Diwali offer post for the Hyryder”."}), 400
    spec = service.spec_for(brand)
    veh = service._vehicle(spec, d.get("vehicle_id"))
    set_usage_kind("creative")
    p = planner.plan(msg[:1500], spec, fmt=d.get("format"), language=d.get("language", "en"),
                     vehicle=veh, preset=d.get("layout_preset"))
    pid = service.remember_plan(_uid(), {"brief": p["brief"], "facts": p["facts"], "brand_id": brand["id"],
                                         "prompt": msg, "vehicle_id": veh["id"] if veh else None})
    b = p["brief"]
    return jsonify({"plan_id": pid, "brief": {k: b.get(k, "") for k in
                                              ("headline", "subheadline", "offer", "cta", "disclaimer",
                                               "visual_direction", "occasion", "layout_preset", "format", "language")},
                    "questions": p["questions"], "notes": p["notes"] + spec["warnings"],
                    "removed": b.get("removed_claims", []), "used_ai": p["used_ai"],
                    "price": _price("creative_new", 40)})


# ---------------------------------------------------------------- generate
@creative_bp.post("/api/creative/generate")
def generate():
    d = request.get_json(silent=True) or {}
    pl = service.recall_plan(d.get("plan_id", ""), _uid())
    if not pl:
        return jsonify({"error": "That plan has expired. Please plan the post again."}), 410
    brand = _brand(pl["brand_id"])
    if not brand:
        return jsonify({"error": "Brand not found"}), 404
    price = _price("creative_new", 40)
    blocked = _need(price)
    if blocked:
        return blocked
    brief, facts = service.apply_edits(pl["brief"], pl["facts"], d.get("edits") or {})
    if d.get("format") in FORMATS:
        brief["format"] = d["format"]
    spec = service.spec_for(brand)
    set_usage_kind("creative")
    scene, scene_err = None, None
    try:
        scene = service.new_scene(brief, spec, bool(pl.get("vehicle_id")))
    except SceneError as e:
        scene_err = str(e)
        logger.warning("Creative scene failed: %s", e)
    store = get_creative_store()
    cid = store.create(_uid(), brand["id"], pl["prompt"], brief, facts, scene)
    cr = store.get(cid, _uid())
    # A failed scene is never charged: the post is still built on a brand
    # background so nothing is lost, and "New scene" can retry.
    charged = price if scene else 0
    v = service.render_version(store, _uid(), cr, brand, brief=brief, facts=facts, fmt=brief["format"],
                               outlet_id=d.get("outlet_id"), vehicle_id=pl.get("vehicle_id"),
                               op="new", tokens=charged)
    bal = _charge(charged, f"Creative: {brief.get('headline', '')[:50]}")
    return jsonify({"creative_id": cid, "version": _view_version(v), "balance": bal, "tokens_used": charged,
                    "scene_error": "The AI background couldn't be generated this time, so a brand-colour "
                                   "background was used and you weren't charged." if scene_err else None})


def _creative_or_404(cid):
    cr = get_creative_store().get(cid, _uid())
    brand = _brand(cr["brand_id"]) if cr else None
    return cr, brand


@creative_bp.post("/api/creative/<cid>/render")
def rerender(cid):
    """New words, layout, format or outlet — re-rendered from the stored scene, no AI call."""
    cr, brand = _creative_or_404(cid)
    if not cr or not brand:
        return jsonify({"error": "Creative not found"}), 404
    d = request.get_json(silent=True) or {}
    base = get_creative_store().version(d.get("from_version", ""), _uid()) or \
        (get_creative_store().versions(cid, _uid()) or [None])[0]
    brief = dict(base["brief"] if base else cr["brief"])
    brief, facts = service.apply_edits(brief, cr["facts"], d.get("edits") or {})
    price = _price("creative_render", 5)
    blocked = _need(price)
    if blocked:
        return blocked
    get_creative_store().update_brief(cid, _uid(), brief, facts)
    cr = get_creative_store().get(cid, _uid())
    v = service.render_version(get_creative_store(), _uid(), cr, brand, brief=brief, facts=facts,
                               fmt=d.get("format") or brief.get("format"),
                               outlet_id=d.get("outlet_id", base["outlet_id"] if base else None),
                               vehicle_id=d["vehicle_id"] if "vehicle_id" in d else brief.get("vehicle_id"),
                               op="edit", tokens=price)
    return jsonify({"version": _view_version(v), "balance": _charge(price, "Creative edit"), "tokens_used": price})


@creative_bp.post("/api/creative/<cid>/pack")
def pack(cid):
    """Every format, or every outlet, in one go — all from the same scene."""
    cr, brand = _creative_or_404(cid)
    if not cr or not brand:
        return jsonify({"error": "Creative not found"}), 404
    d = request.get_json(silent=True) or {}
    latest = (get_creative_store().versions(cid, _uid()) or [None])[0]
    brief = dict(latest["brief"] if latest else cr["brief"])
    spec = service.spec_for(brand)
    if d.get("kind") == "outlets":
        jobs = [(brief.get("format"), o["id"]) for o in spec["outlets"]]
        if not jobs:
            return jsonify({"error": "Add your outlets in Brand Kit first."}), 400
    else:
        fmts = [f for f in (d.get("formats") or list(FORMATS)) if f in FORMATS]
        jobs = [(f, latest["outlet_id"] if latest else None) for f in fmts]
    jobs = jobs[:12]
    price = _price("creative_render", 5) * len(jobs)
    blocked = _need(price)
    if blocked:
        return blocked
    each = _price("creative_render", 5)
    out = [_view_version(service.render_version(get_creative_store(), _uid(), cr, brand, brief=brief,
                                                facts=cr["facts"], fmt=f, outlet_id=o,
                                                vehicle_id=brief.get("vehicle_id"), op="pack", tokens=each))
           for f, o in jobs]
    return jsonify({"versions": out, "balance": _charge(price, f"Creative pack ×{len(jobs)}"), "tokens_used": price})


@creative_bp.post("/api/creative/<cid>/scene")
def scene(cid):
    """Change the AI background: an edit instruction, or a brand-new scene."""
    cr, brand = _creative_or_404(cid)
    if not cr or not brand:
        return jsonify({"error": "Creative not found"}), 404
    d = request.get_json(silent=True) or {}
    instruction = (d.get("instruction") or "").strip()[:400]
    price = _price("creative_scene", 25)
    blocked = _need(price)
    if blocked:
        return blocked
    store = get_creative_store()
    latest = (store.versions(cid, _uid()) or [None])[0]
    brief = dict(latest["brief"] if latest else cr["brief"])
    spec = service.spec_for(brand)
    set_usage_kind("creative")
    old = store.scene_bytes(cr)
    try:
        if instruction and old:
            new = service.edit_scene(old, instruction, brief.get("format", "ig_square"))
        else:
            if instruction:
                brief["visual_direction"] = f"{brief.get('visual_direction', '')}; {instruction}".strip("; ")
            brief["scene_prompt"] = planner.scene_prompt(brief, spec, bool(brief.get("vehicle_id")))
            new = service.new_scene(brief, spec, bool(brief.get("vehicle_id")))
    except SceneError:
        return jsonify({"error": "The AI couldn't change the background just now. You weren't charged — "
                                 "please try again in a minute."}), 502
    store.set_scene(cid, _uid(), new)
    store.update_brief(cid, _uid(), brief, cr["facts"])
    cr = store.get(cid, _uid())
    v = service.render_version(store, _uid(), cr, brand, brief=brief, facts=cr["facts"],
                               fmt=brief.get("format"), outlet_id=latest["outlet_id"] if latest else None,
                               vehicle_id=brief.get("vehicle_id"), op="scene", tokens=price)
    return jsonify({"version": _view_version(v), "balance": _charge(price, "Creative scene"), "tokens_used": price})


# ----------------------------------------------------------------- library
@creative_bp.get("/api/creative")
def library():
    items = get_creative_store().list(_uid())
    for it in items:
        it["thumb"] = f"/api/creative/version/{it['latest']}/image?thumb=1" if it.get("latest") else None
    return jsonify({"items": items})


@creative_bp.get("/api/creative/<cid>")
def creative_get(cid):
    cr = get_creative_store().get(cid, _uid())
    if not cr:
        return jsonify({"error": "Creative not found"}), 404
    return jsonify({"id": cid, "brand_id": cr["brand_id"], "title": cr["title"], "prompt": cr["prompt"],
                    "versions": [_view_version(v) for v in get_creative_store().versions(cid, _uid())]})


@creative_bp.delete("/api/creative/<cid>")
def creative_delete(cid):
    ok = get_creative_store().delete(cid, _uid())
    return (jsonify({"ok": True}) if ok else (jsonify({"error": "Creative not found"}), 404))


@creative_bp.get("/api/creative/version/<vid>/image")
def version_image(vid):
    v = get_creative_store().version(vid, _uid())
    if not v:
        return jsonify({"error": "Not found"}), 404
    from pathlib import Path
    if request.args.get("thumb"):
        return send_file(v["thumb_path"], mimetype="image/jpeg", max_age=3600)
    png = Path(v["image_path"]).read_bytes()
    if not request.args.get("dl"):
        return send_file(io.BytesIO(png), mimetype="image/png", max_age=3600)
    # A creative that fails a critical Brand Check (invented price, missing
    # disclaimer…) only downloads with a stated reason, which is logged.
    if v["report"].get("verdict") == "blocked":
        reason = (request.args.get("override") or "").strip()
        if len(reason) < 5:
            fails = [c["label"] for c in v["report"]["checks"] if c["critical"] and c["status"] == "failed"]
            return jsonify({"error": "blocked", "reasons": fails,
                            "message": "This creative failed a critical brand check: " + ", ".join(fails)}), 409
        logger.warning("Creative %s downloaded despite blocked check by %s: %s", vid, _uid(), reason[:200])
    fmt = "jpg" if request.args.get("fmt") == "jpg" else "png"
    name = f"creative-{v['format']}-v{v['version']}.{fmt}"
    return send_file(io.BytesIO(export(png, fmt)), mimetype="image/jpeg" if fmt == "jpg" else "image/png",
                     as_attachment=True, download_name=name)

"""
Creative Studio storage: brand profiles, their assets, creatives and versions.

Everything is per user (the app's tenancy unit). Files live under
data/creative/<user_id>/; rows here only point at them. A creative keeps its
AI scene once, and every later edit — new words, another format, another
outlet — is a new version rendered from that same scene, which is why those
edits cost no AI call.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import get_settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS creative_brands (
    id TEXT PRIMARY KEY, user_id TEXT, name TEXT, data TEXT,
    created_at TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS idx_cbrand_user ON creative_brands(user_id);

CREATE TABLE IF NOT EXISTS creative_assets (
    id TEXT PRIMARY KEY, user_id TEXT, brand_id TEXT, kind TEXT, label TEXT,
    path TEXT, w INTEGER, h INTEGER, has_alpha INTEGER, created_at TEXT);
CREATE INDEX IF NOT EXISTS idx_casset_brand ON creative_assets(brand_id);

CREATE TABLE IF NOT EXISTS creatives (
    id TEXT PRIMARY KEY, user_id TEXT, brand_id TEXT, title TEXT, prompt TEXT,
    brief TEXT, facts TEXT, scene_path TEXT, scene_ok INTEGER,
    created_at TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS idx_creative_user ON creatives(user_id, updated_at);

CREATE TABLE IF NOT EXISTS creative_versions (
    id TEXT PRIMARY KEY, creative_id TEXT, user_id TEXT, version INTEGER,
    format TEXT, outlet_id TEXT, op TEXT, image_path TEXT, thumb_path TEXT,
    layout TEXT, brief TEXT, report TEXT, tokens INTEGER, created_at TEXT);
CREATE INDEX IF NOT EXISTS idx_cver_creative ON creative_versions(creative_id, version);
"""

ASSET_KINDS = ("dealer_logo", "oem_logo", "vehicle")


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class CreativeStore:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or get_settings().storage.sqlite_db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._c() as c:
            c.executescript(_SCHEMA)

    def _c(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.db_path), timeout=30)
        c.row_factory = sqlite3.Row
        return c

    def files_dir(self, user_id: str) -> Path:
        d = self.db_path.parent / "creative" / user_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ------------------------------------------------------------- brands
    def brands(self, user_id: str) -> List[Dict[str, Any]]:
        with self._c() as c:
            rows = c.execute("SELECT * FROM creative_brands WHERE user_id=? ORDER BY updated_at DESC",
                             (user_id,)).fetchall()
        return [self._brand(r) for r in rows]

    def brand(self, bid: str, user_id: str) -> Optional[Dict[str, Any]]:
        with self._c() as c:
            r = c.execute("SELECT * FROM creative_brands WHERE id=? AND user_id=?", (bid, user_id)).fetchone()
        return self._brand(r) if r else None

    def _brand(self, r) -> Dict[str, Any]:
        d = dict(r)
        d["data"] = json.loads(d["data"] or "{}")
        d["assets"] = self.assets(d["id"], d["user_id"])
        return d

    def save_brand(self, user_id: str, data: Dict[str, Any], bid: Optional[str] = None) -> str:
        now = _now()
        with self._lock, self._c() as c:
            if bid:
                c.execute("UPDATE creative_brands SET name=?, data=?, updated_at=? WHERE id=? AND user_id=?",
                          (data["name"], json.dumps(data, ensure_ascii=False), now, bid, user_id))
                return bid
            bid = _id("br")
            c.execute("INSERT INTO creative_brands VALUES (?,?,?,?,?,?)",
                      (bid, user_id, data["name"], json.dumps(data, ensure_ascii=False), now, now))
            return bid

    def delete_brand(self, bid: str, user_id: str) -> bool:
        b = self.brand(bid, user_id)
        if not b:
            return False
        for a in b["assets"]:
            self.delete_asset(a["id"], user_id)
        with self._lock, self._c() as c:
            c.execute("DELETE FROM creative_brands WHERE id=? AND user_id=?", (bid, user_id))
        return True

    # ------------------------------------------------------------- assets
    def assets(self, brand_id: str, user_id: str) -> List[Dict[str, Any]]:
        with self._c() as c:
            rows = c.execute("SELECT * FROM creative_assets WHERE brand_id=? AND user_id=? ORDER BY created_at",
                             (brand_id, user_id)).fetchall()
        return [dict(r, has_alpha=bool(r["has_alpha"])) for r in rows]

    def asset(self, aid: str, user_id: str) -> Optional[Dict[str, Any]]:
        with self._c() as c:
            r = c.execute("SELECT * FROM creative_assets WHERE id=? AND user_id=?", (aid, user_id)).fetchone()
        return dict(r, has_alpha=bool(r["has_alpha"])) if r else None

    def add_asset(self, user_id: str, brand_id: str, kind: str, label: str, png: bytes,
                  w: int, h: int, has_alpha: bool) -> Dict[str, Any]:
        aid = _id("as")
        path = self.files_dir(user_id) / f"{aid}.png"
        path.write_bytes(png)
        with self._lock, self._c() as c:
            c.execute("INSERT INTO creative_assets VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (aid, user_id, brand_id, kind, label[:80], str(path), w, h, int(has_alpha), _now()))
        return self.asset(aid, user_id)  # type: ignore[return-value]

    def delete_asset(self, aid: str, user_id: str) -> bool:
        a = self.asset(aid, user_id)
        if not a:
            return False
        with self._lock, self._c() as c:
            c.execute("DELETE FROM creative_assets WHERE id=? AND user_id=?", (aid, user_id))
        Path(a["path"]).unlink(missing_ok=True)
        return True

    def asset_bytes(self, aid: str, user_id: str) -> Optional[bytes]:
        a = self.asset(aid, user_id)
        p = Path(a["path"]) if a else None
        return p.read_bytes() if p and p.exists() else None

    # ---------------------------------------------------------- creatives
    def create(self, user_id: str, brand_id: str, prompt: str, brief: Dict[str, Any],
               facts: List[str], scene: Optional[bytes]) -> str:
        cid = _id("cr")
        scene_path = ""
        if scene:
            scene_path = str(self.files_dir(user_id) / f"{cid}_scene.png")
            Path(scene_path).write_bytes(scene)
        now = _now()
        with self._lock, self._c() as c:
            c.execute("INSERT INTO creatives VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (cid, user_id, brand_id, (brief.get("headline") or prompt)[:120], prompt[:2000],
                       json.dumps(brief, ensure_ascii=False), json.dumps(facts, ensure_ascii=False),
                       scene_path, int(bool(scene)), now, now))
        return cid

    def set_scene(self, cid: str, user_id: str, scene: bytes) -> None:
        path = self.files_dir(user_id) / f"{cid}_scene_{uuid.uuid4().hex[:6]}.png"
        path.write_bytes(scene)
        with self._lock, self._c() as c:
            c.execute("UPDATE creatives SET scene_path=?, scene_ok=1, updated_at=? WHERE id=? AND user_id=?",
                      (str(path), _now(), cid, user_id))

    def update_brief(self, cid: str, user_id: str, brief: Dict[str, Any], facts: List[str]) -> None:
        with self._lock, self._c() as c:
            c.execute("UPDATE creatives SET brief=?, facts=?, title=?, updated_at=? WHERE id=? AND user_id=?",
                      (json.dumps(brief, ensure_ascii=False), json.dumps(facts, ensure_ascii=False),
                       (brief.get("headline") or "Creative")[:120], _now(), cid, user_id))

    def get(self, cid: str, user_id: str) -> Optional[Dict[str, Any]]:
        with self._c() as c:
            r = c.execute("SELECT * FROM creatives WHERE id=? AND user_id=?", (cid, user_id)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["brief"] = json.loads(d["brief"] or "{}")
        d["facts"] = json.loads(d["facts"] or "[]")
        d["scene_ok"] = bool(d["scene_ok"])
        return d

    def scene_bytes(self, cr: Dict[str, Any]) -> Optional[bytes]:
        p = Path(cr.get("scene_path") or "")
        return p.read_bytes() if cr.get("scene_path") and p.exists() else None

    def list(self, user_id: str, limit: int = 40) -> List[Dict[str, Any]]:
        with self._c() as c:
            rows = c.execute(
                "SELECT c.id, c.title, c.brand_id, c.updated_at, c.scene_ok, "
                "(SELECT id FROM creative_versions v WHERE v.creative_id=c.id ORDER BY version DESC LIMIT 1) AS latest, "
                "(SELECT COUNT(*) FROM creative_versions v WHERE v.creative_id=c.id) AS versions "
                "FROM creatives c WHERE c.user_id=? ORDER BY c.updated_at DESC LIMIT ?", (user_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def delete(self, cid: str, user_id: str) -> bool:
        cr = self.get(cid, user_id)
        if not cr:
            return False
        for v in self.versions(cid, user_id):
            for k in ("image_path", "thumb_path"):
                Path(v[k]).unlink(missing_ok=True)
        if cr.get("scene_path"):
            Path(cr["scene_path"]).unlink(missing_ok=True)
        with self._lock, self._c() as c:
            c.execute("DELETE FROM creative_versions WHERE creative_id=? AND user_id=?", (cid, user_id))
            c.execute("DELETE FROM creatives WHERE id=? AND user_id=?", (cid, user_id))
        return True

    # ----------------------------------------------------------- versions
    def add_version(self, cid: str, user_id: str, *, fmt: str, outlet_id: str, op: str, png: bytes,
                    thumb: bytes, layout: Dict[str, Any], brief: Dict[str, Any], report: Dict[str, Any],
                    tokens: int) -> Dict[str, Any]:
        vid = _id("cv")
        d = self.files_dir(user_id)
        img, th = d / f"{vid}.png", d / f"{vid}_t.jpg"
        img.write_bytes(png)
        th.write_bytes(thumb)
        with self._lock, self._c() as c:
            n = c.execute("SELECT COALESCE(MAX(version),0) FROM creative_versions WHERE creative_id=?",
                          (cid,)).fetchone()[0] + 1
            c.execute("INSERT INTO creative_versions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (vid, cid, user_id, n, fmt, outlet_id or "", op, str(img), str(th),
                       json.dumps(layout, ensure_ascii=False), json.dumps(brief, ensure_ascii=False),
                       json.dumps(report, ensure_ascii=False), tokens, _now()))
            c.execute("UPDATE creatives SET updated_at=? WHERE id=?", (_now(), cid))
        return self.version(vid, user_id)  # type: ignore[return-value]

    def _ver(self, r) -> Dict[str, Any]:
        d = dict(r)
        for k in ("layout", "brief", "report"):
            d[k] = json.loads(d[k] or "{}")
        return d

    def version(self, vid: str, user_id: str) -> Optional[Dict[str, Any]]:
        with self._c() as c:
            r = c.execute("SELECT * FROM creative_versions WHERE id=? AND user_id=?", (vid, user_id)).fetchone()
        return self._ver(r) if r else None

    def versions(self, cid: str, user_id: str) -> List[Dict[str, Any]]:
        with self._c() as c:
            rows = c.execute("SELECT * FROM creative_versions WHERE creative_id=? AND user_id=? ORDER BY version DESC",
                             (cid, user_id)).fetchall()
        return [self._ver(r) for r in rows]


_store: Optional[CreativeStore] = None


def get_creative_store() -> CreativeStore:
    global _store
    if _store is None:
        _store = CreativeStore()
    return _store

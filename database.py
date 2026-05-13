"""
database.py — SQLite永続化モジュール v4
  - estimated_profit カラム追加（DB保存時に利益確定）
  - FTS5 trigram全文検索
  - スレッドローカル接続の使い回し
"""
import os
import re
import sqlite3
import threading
from contextlib import contextmanager

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "products.db")

_local = threading.local()

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS products (
    jan_code          TEXT PRIMARY KEY,
    product_name      TEXT NOT NULL,
    category          TEXT DEFAULT '',
    amazon_price      INTEGER,
    rakuten_price     INTEGER,
    rakuten_url       TEXT DEFAULT '',
    yahoo_price       INTEGER,
    yahoo_url         TEXT DEFAULT '',
    yafuoku_price     INTEGER,
    yafuoku_url       TEXT DEFAULT '',
    yafuoku_end_time  TEXT DEFAULT '',
    amazon_url        TEXT DEFAULT '',
    keepa_url         TEXT DEFAULT '',
    aucfan_url        TEXT DEFAULT '',
    image_url         TEXT DEFAULT '',
    keyword           TEXT DEFAULT '',
    estimated_profit     INTEGER DEFAULT NULL,
    sales_rank_drops_30  INTEGER DEFAULT NULL,
    amazon_in_stock      INTEGER DEFAULT NULL,
    is_new_flag          INTEGER DEFAULT 1,
    matched              INTEGER DEFAULT 0,
    updated_at           TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jan      ON products (jan_code);
CREATE INDEX IF NOT EXISTS idx_updated  ON products (updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_keyword  ON products (keyword);
CREATE INDEX IF NOT EXISTS idx_category ON products (category);
CREATE INDEX IF NOT EXISTS idx_profit   ON products (estimated_profit DESC);
"""

_FTS_TABLE = """
CREATE VIRTUAL TABLE IF NOT EXISTS products_fts USING fts5(
    product_name,
    keyword,
    content='products',
    content_rowid='rowid',
    tokenize='trigram'
);
"""

_FTS_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS products_ai AFTER INSERT ON products BEGIN
  INSERT INTO products_fts(rowid, product_name, keyword)
  VALUES (new.rowid, new.product_name, new.keyword);
END;
CREATE TRIGGER IF NOT EXISTS products_au AFTER UPDATE ON products BEGIN
  INSERT INTO products_fts(products_fts, rowid, product_name, keyword)
  VALUES ('delete', old.rowid, old.product_name, old.keyword);
  INSERT INTO products_fts(rowid, product_name, keyword)
  VALUES (new.rowid, new.product_name, new.keyword);
END;
CREATE TRIGGER IF NOT EXISTS products_ad AFTER DELETE ON products BEGIN
  INSERT INTO products_fts(products_fts, rowid, product_name, keyword)
  VALUES ('delete', old.rowid, old.product_name, old.keyword);
END;
"""

_KEYWORDS_SCHEMA = """
CREATE TABLE IF NOT EXISTS keywords (
    keyword  TEXT PRIMARY KEY,
    added_at TEXT NOT NULL
);
"""


def _open_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def _get_conn() -> sqlite3.Connection:
    """スレッドローカルな接続（なければ新規作成して使い回す）"""
    con = getattr(_local, "conn", None)
    if con is None:
        con = _open_conn()
        _local.conn = con
    return con


@contextmanager
def _conn():
    """書き込みトランザクション用コンテキスト"""
    con = _get_conn()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise


def _reset_thread_conn():
    con = getattr(_local, "conn", None)
    if con is not None:
        try:
            con.close()
        except Exception:
            pass
        _local.conn = None


def init_db():
    """DB初期化 + スキーママイグレーション + FTS5構築"""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = _open_conn()
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(products)").fetchall()}
        # 旧スキーマ（product_key）を削除
        if cols and "product_key" in cols:
            con.execute("DROP TABLE products")
            con.commit()
            cols = set()
        # 新カラムがない既存DBにマイグレーション
        new_cols = {
            "estimated_profit":    "ALTER TABLE products ADD COLUMN estimated_profit INTEGER DEFAULT NULL",
            "sales_rank_drops_30": "ALTER TABLE products ADD COLUMN sales_rank_drops_30 INTEGER DEFAULT NULL",
            "amazon_in_stock":     "ALTER TABLE products ADD COLUMN amazon_in_stock INTEGER DEFAULT NULL",
        }
        for col, sql in new_cols.items():
            if cols and col not in cols:
                con.execute(sql)
        if cols and "estimated_profit" not in cols:
            con.execute("CREATE INDEX IF NOT EXISTS idx_profit ON products (estimated_profit DESC)")
        con.commit()
    except Exception:
        pass

    con.executescript(SCHEMA)

    try:
        con.executescript(_FTS_TABLE)
        con.executescript(_FTS_TRIGGERS)
        con.execute("INSERT INTO products_fts(products_fts) VALUES('rebuild')")
        con.commit()
    except Exception:
        pass  # FTS5非対応環境でも継続

    con.executescript(_KEYWORDS_SCHEMA)
    con.commit()

    con.close()
    _reset_thread_conn()


def upsert_product(p: dict):
    with _conn() as con:
        con.execute("""
            INSERT OR REPLACE INTO products (
                jan_code, product_name, category,
                amazon_price, rakuten_price, rakuten_url,
                yahoo_price,  yahoo_url,
                yafuoku_price, yafuoku_url, yafuoku_end_time,
                amazon_url, keepa_url, aucfan_url,
                image_url, keyword, estimated_profit,
                sales_rank_drops_30, amazon_in_stock,
                is_new_flag, matched, updated_at
            ) VALUES (
                :jan_code, :product_name, :category,
                :amazon_price, :rakuten_price, :rakuten_url,
                :yahoo_price,  :yahoo_url,
                :yafuoku_price, :yafuoku_url, :yafuoku_end_time,
                :amazon_url, :keepa_url, :aucfan_url,
                :image_url, :keyword, :estimated_profit,
                :sales_rank_drops_30, :amazon_in_stock,
                1, :matched, datetime('now','localtime')
            )
        """, {
            "jan_code":            p.get("jan_code", ""),
            "product_name":        p.get("product_name", ""),
            "category":            p.get("category", ""),
            "amazon_price":        p.get("amazon_price"),
            "rakuten_price":       p.get("rakuten_price"),
            "rakuten_url":         p.get("rakuten_url", ""),
            "yahoo_price":         p.get("yahoo_price"),
            "yahoo_url":           p.get("yahoo_url", ""),
            "yafuoku_price":       p.get("yafuoku_price"),
            "yafuoku_url":         p.get("yafuoku_url", ""),
            "yafuoku_end_time":    p.get("yafuoku_end_time", ""),
            "amazon_url":          p.get("amazon_url", ""),
            "keepa_url":           p.get("keepa_url", ""),
            "aucfan_url":          p.get("aucfan_url", ""),
            "image_url":           p.get("image_url", ""),
            "keyword":             p.get("keyword", ""),
            "estimated_profit":    p.get("estimated_profit"),
            "sales_rank_drops_30": p.get("sales_rank_drops_30"),
            "amazon_in_stock":     p.get("amazon_in_stock"),
            "matched":             1 if p.get("matched") else 0,
        })


def _fts_query(keyword: str) -> str:
    return re.sub(r'["\'\\]', ' ', keyword).strip()


def search_products(keyword: str = "", category: str = "",
                    profit_positive: bool = False,
                    offset: int = 0, limit: int = 50) -> list:
    con = _get_conn()

    conditions, params = [], []
    use_fts = bool(keyword)

    if profit_positive:
        conditions.append("estimated_profit > 0")

    if category:
        tbl = "p" if use_fts else "products"
        conditions.append(f"{tbl}.category = ?")
        params.append(category)

    try:
        if use_fts:
            fts_params  = [_fts_query(keyword)] + params + [limit, offset]
            where_extra = ("AND " + " AND ".join(conditions)) if conditions else ""
            rows = con.execute(
                f"""SELECT p.* FROM products p
                    WHERE p.rowid IN (
                        SELECT rowid FROM products_fts WHERE products_fts MATCH ?
                    )
                    {where_extra}
                    ORDER BY p.estimated_profit DESC, p.updated_at DESC
                    LIMIT ? OFFSET ?""",
                fts_params,
            ).fetchall()
        else:
            where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
            order = "estimated_profit DESC, updated_at DESC" if profit_positive else "updated_at DESC"
            rows = con.execute(
                f"SELECT * FROM products {where} ORDER BY {order} LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
    except Exception:
        # FTS5失敗 → LIKE フォールバック
        fb_conds, fb_params = [], []
        if keyword:
            fb_conds.append("(keyword LIKE ? OR product_name LIKE ?)")
            fb_params += [f"%{keyword}%", f"%{keyword}%"]
        if category:
            fb_conds.append("category = ?")
            fb_params.append(category)
        if profit_positive:
            fb_conds.append("estimated_profit > 0")
        where = ("WHERE " + " AND ".join(fb_conds)) if fb_conds else ""
        rows = con.execute(
            f"SELECT * FROM products {where} ORDER BY estimated_profit DESC, updated_at DESC LIMIT ? OFFSET ?",
            fb_params + [limit, offset],
        ).fetchall()

    return [dict(r) for r in rows]


def count_products(keyword: str = "", category: str = "",
                   profit_positive: bool = False) -> int:
    con = _get_conn()
    try:
        if keyword:
            conditions, params = [], [_fts_query(keyword)]
            if profit_positive:
                conditions.append("estimated_profit > 0")
            if category:
                conditions.append("p.category = ?")
                params.append(category)
            where_extra = ("AND " + " AND ".join(conditions)) if conditions else ""
            return con.execute(
                f"""SELECT COUNT(*) FROM products p
                    WHERE p.rowid IN (
                        SELECT rowid FROM products_fts WHERE products_fts MATCH ?
                    )
                    {where_extra}""",
                params,
            ).fetchone()[0]
    except Exception:
        pass
    # LIKE フォールバック
    conditions, params = [], []
    if keyword:
        conditions.append("(keyword LIKE ? OR product_name LIKE ?)")
        params += [f"%{keyword}%", f"%{keyword}%"]
    if category:
        conditions.append("category = ?")
        params.append(category)
    if profit_positive:
        conditions.append("estimated_profit > 0")
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    return con.execute(
        f"SELECT COUNT(*) FROM products {where}", params
    ).fetchone()[0]


def get_stats() -> dict:
    con = _get_conn()
    total       = con.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    profitable  = con.execute("SELECT COUNT(*) FROM products WHERE estimated_profit > 0").fetchone()[0]
    last_upd    = con.execute("SELECT MAX(updated_at) FROM products").fetchone()[0]
    return {"total": total, "profitable": profitable, "last_updated": last_upd}


def add_keyword(keyword: str) -> bool:
    """キーワードを追加（重複は無視）。新規追加なら True を返す。"""
    with _conn() as con:
        con.execute(
            "INSERT OR IGNORE INTO keywords (keyword, added_at) "
            "VALUES (?, datetime('now','localtime'))",
            (keyword,),
        )
        changed = con.execute("SELECT changes()").fetchone()[0]
    return changed > 0


def get_keywords() -> list:
    """保存済みキーワードを追加日時順で返す。"""
    con = _get_conn()
    try:
        rows = con.execute(
            "SELECT keyword FROM keywords ORDER BY added_at ASC"
        ).fetchall()
        return [r[0] for r in rows]
    except Exception:
        return []

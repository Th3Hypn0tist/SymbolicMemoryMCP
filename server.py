from __future__ import annotations

from dataclasses import dataclass
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import unquote
import argparse, json, sys
import sqlite3
import hashlib
import datetime
import re
from typing import Optional, List, Dict, Tuple


DB_PATH = "sm.db"
PROTOCOL_VERSION = "2025-06-18"


# ----------------------------
# DB INIT
# ----------------------------
def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute("""
    CREATE TABLE IF NOT EXISTS texts (
        symbol TEXT PRIMARY KEY,
        body TEXT NOT NULL,
        cat TEXT NULL,
        subcat TEXT NULL,
        hash TEXT NOT NULL,
        ts_created TEXT NOT NULL,
        ts_updated TEXT NOT NULL
    )
    """)

    c.execute("""
    CREATE TABLE IF NOT EXISTS aliases (
        alias TEXT PRIMARY KEY,
        symbol TEXT NOT NULL
    )
    """)

    # indexes for scale
    c.execute("CREATE INDEX IF NOT EXISTS idx_texts_cat_sub ON texts(cat, subcat)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_alias_symbol ON aliases(symbol)")

    conn.commit()
    conn.close()




# ----------------------------
# MODELS
# ----------------------------
@dataclass
class SaveArgs:
    symbol: str
    text: str
    cat: Optional[str] = None
    subcat: Optional[str] = None
    aliases: Optional[List[str]] = None

# ----------------------------
# HELPERS
# ----------------------------
def now_iso() -> str:
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_TOKEN_RE = re.compile(r"[a-z0-9_]+", re.IGNORECASE)


def tokenize(text: str, max_tokens: int = 80) -> List[str]:
    # deterministic, lightweight
    toks = _TOKEN_RE.findall(text.lower())
    # de-dup while preserving order
    seen = set()
    out = []
    for t in toks:
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= max_tokens:
            break
    return out


def jaccard(a: List[str], b: List[str]) -> float:
    sa = set(a)
    sb = set(b)
    if not sa and not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union else 0.0


def resolve_symbol(sym: str) -> Optional[str]:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute("SELECT symbol FROM texts WHERE symbol=?", (sym,))
    row = c.fetchone()
    if row:
        conn.close()
        return sym

    c.execute("SELECT symbol FROM aliases WHERE alias=?", (sym,))
    row = c.fetchone()
    conn.close()
    return row[0] if row else None


def get_existing_meta(symbol: str) -> Tuple[Optional[str], Optional[str]]:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT cat, subcat FROM texts WHERE symbol=?", (symbol,))
    row = c.fetchone()
    conn.close()
    if not row:
        return None, None
    return row[0], row[1]


def save_text(args: SaveArgs) -> Dict[str, object]:
    ts = now_iso()
    h = sha256_text(args.text)

    prev_cat, prev_subcat = get_existing_meta(args.symbol)

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # detect first create
    c.execute("SELECT 1 FROM texts WHERE symbol=?", (args.symbol,))
    existed = c.fetchone() is not None

    if existed:
        c.execute("""
        UPDATE texts
           SET body=?,
               cat=?,
               subcat=?,
               hash=?,
               ts_updated=?
         WHERE symbol=?
        """, (args.text, args.cat, args.subcat, h, ts, args.symbol))
        ts_created = None
        c.execute("SELECT ts_created FROM texts WHERE symbol=?", (args.symbol,))
        row = c.fetchone()
        ts_created = row[0] if row else ts
    else:
        c.execute("""
        INSERT INTO texts(symbol, body, cat, subcat, hash, ts_created, ts_updated)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (args.symbol, args.text, args.cat, args.subcat, h, ts, ts))
        ts_created = ts

    if args.aliases:
        for a in args.aliases:
            a = a.strip()
            if not a:
                continue
            c.execute("INSERT OR REPLACE INTO aliases(alias, symbol) VALUES (?, ?)", (a, args.symbol))

    conn.commit()
    conn.close()

    return {
        "status": "created" if not existed else "updated",
        "symbol": args.symbol,
        "hash": h,
        "ts_created": ts_created,
        "ts_updated": ts,
        "prev": {"cat": prev_cat, "subcat": prev_subcat},
    }


def suggest_taxonomy(symbol: str, text: str, limit_rows: int = 2000, min_sim: float = 0.10) -> Dict[str, object] | None:
    """
    Deterministic, no-LLM suggestion:
    - compute token set for new text
    - scan up to limit_rows existing rows
    - aggregate similarity weights by cat and subcat (only those that exist)
    """
    new_toks = tokenize(f"{symbol} {text}", max_tokens=80)
    if not new_toks:
        return None

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
      SELECT symbol, body, cat, subcat
        FROM texts
       WHERE cat IS NOT NULL OR subcat IS NOT NULL
       LIMIT ?
    """, (limit_rows,))
    rows = c.fetchall()
    conn.close()

    if not rows:
        return None

    cat_scores: Dict[str, float] = {}
    subcat_scores: Dict[str, float] = {}
    neighbors: List[Tuple[str, float]] = []

    for sym, body, cat, subcat in rows:
        # short-circuit: if no taxonomy, skip
        if not cat and not subcat:
            continue
        toks = tokenize(f"{sym} {body}", max_tokens=80)
        sim = jaccard(new_toks, toks)
        if sim < min_sim:
            continue
        neighbors.append((sym, sim))
        if cat:
            cat_scores[cat] = cat_scores.get(cat, 0.0) + sim
        if cat and subcat:
            key = f"{cat}::{subcat}"
            subcat_scores[key] = subcat_scores.get(key, 0.0) + sim

    if not cat_scores and not subcat_scores:
        return None

    neighbors.sort(key=lambda x: x[1], reverse=True)
    neighbors = neighbors[:5]

    def top_n(d: Dict[str, float], n: int = 3) -> List[Dict[str, object]]:
        items = sorted(d.items(), key=lambda kv: kv[1], reverse=True)[:n]
        total = sum(d.values()) or 1.0
        out = []
        for k, v in items:
            out.append({"value": k, "score": round(v / total, 4)})
        return out

    cats = top_n(cat_scores, 3)

    subcats = []
    if subcat_scores:
        # convert to cat/subcat outputs with normalized score
        items = sorted(subcat_scores.items(), key=lambda kv: kv[1], reverse=True)[:3]
        total = sum(subcat_scores.values()) or 1.0
        for k, v in items:
            cat, subcat = k.split("::", 1)
            subcats.append({"cat": cat, "value": subcat, "score": round(v / total, 4)})

    return {
        "cat": cats,
        "subcat": subcats,
        "neighbors": [{"symbol": s, "sim": round(sim, 4)} for s, sim in neighbors],
    }



PREFIX = "MCP#:SM:"
VERSION = "1.2.0"

def key(symbol, root=False):
    if not isinstance(symbol, str) or not symbol.startswith(PREFIX):
        raise ValueError("Expected MCP#:SM: address")
    value = symbol[len(PREFIX):]
    if not value and root:
        return value
    if not value or len(value) > 512 or any(not part or any(ord(c)<32 for c in part) for part in value.split(":")):
        raise ValueError("Invalid symbol")
    return value

def page(args):
    offset, limit = args.get("offset", 0), args.get("limit", 100)
    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 1000:
        raise ValueError("Invalid pagination")
    return offset, limit

def memory_list(args):
    parent = key(args.get("symbol", PREFIX), True)
    offset, limit = page(args)
    recursive = args.get("recursive", False)
    if type(recursive) is not bool:
        raise ValueError("Invalid recursive flag")
    prefix = parent + ":" if parent else ""
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute("SELECT symbol FROM texts WHERE substr(symbol,1,?)=? ORDER BY symbol", (len(prefix), prefix))
        entries = {}
        for (symbol,) in rows:
            tail = symbol[len(prefix):]
            if not tail:
                continue
            parts = tail.split(":")
            for n in (range(1,len(parts)+1) if recursive else (1,)):
                name = ":".join(parts[:n])
                item = entries.setdefault(name, {"name":name,"symbol":PREFIX+prefix+name,"has_content":False,"has_children":False})
                item["has_content"] |= n == len(parts)
                item["has_children"] |= n < len(parts)
    items = sorted(entries.values(), key=lambda x:x["name"])
    return {"symbol":PREFIX+parent,"entries":items[offset:offset+limit],"truncated":offset+limit<len(items),"next_offset":offset+limit if offset+limit<len(items) else None}

def read_memory(symbol):
    resolved = resolve_symbol(key(symbol))
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT body,hash FROM texts WHERE symbol=?", (resolved,)).fetchone()
    if not row:
        raise ValueError("NOT_FOUND")
    return {"symbol":PREFIX+resolved,"text":row[0],"hash":row[1]}

def conditional_write(name, args):
    required = {"symbol", "text"} | ({"expected_hash"} if name == "memory_replace" else set())
    if set(args) != required:
        raise ValueError("Invalid arguments")
    symbol = key(args["symbol"])
    body = args["text"]
    if not isinstance(body, str) or len(body.encode("utf-8")) > 2*1024*1024:
        raise ValueError("Invalid text")
    expected = args.get("expected_hash")
    if name == "memory_replace" and (not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)):
        raise ValueError("Invalid expected_hash")
    h, ts = sha256_text(body), now_iso()
    conn = sqlite3.connect(DB_PATH)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM aliases WHERE alias=?", (symbol,)).fetchone():
                raise ValueError("ALIAS_NOT_ALLOWED")
            if name == "memory_create":
                cursor = conn.execute("INSERT INTO texts(symbol,body,hash,ts_created,ts_updated) VALUES (?,?,?,?,?) ON CONFLICT(symbol) DO NOTHING", (symbol,body,h,ts,ts))
                if cursor.rowcount != 1:
                    raise ValueError("ALREADY_EXISTS")
            else:
                cursor = conn.execute("UPDATE texts SET body=?,hash=?,ts_updated=? WHERE symbol=? AND hash=?", (body,h,ts,symbol,expected))
                if cursor.rowcount != 1:
                    raise ValueError("CONFLICT")
    finally:
        conn.close()
    return {"symbol":PREFIX+symbol,"hash":h,"status":"created" if name == "memory_create" else "updated"}


def create_session(args):
    """Publish both exact-address session texts or neither."""
    if set(args) != {"symbol","task","handover"}:
        raise ValueError("Invalid arguments")
    root=key(args["symbol"])
    task, handover=args["task"],args["handover"]
    if not all(isinstance(body,str) and len(body.encode("utf-8"))<=2*1024*1024
               for body in (task,handover)):
        raise ValueError("Invalid session text")
    task_symbol=root+":task"
    handover_symbol=root+":handover"
    key(PREFIX+handover_symbol)
    prefix=root+":"
    conn=sqlite3.connect(DB_PATH)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM texts WHERE symbol=? OR substr(symbol,1,?)=? LIMIT 1",
                            (root,len(prefix),prefix)).fetchone():
                raise ValueError("ALREADY_EXISTS")
            if conn.execute("SELECT 1 FROM aliases WHERE alias=? OR substr(alias,1,?)=? LIMIT 1",
                            (root,len(prefix),prefix)).fetchone():
                raise ValueError("ALIAS_NOT_ALLOWED")
            ts=now_iso()
            conn.executemany("INSERT INTO texts(symbol,body,hash,ts_created,ts_updated) VALUES (?,?,?,?,?)",
                [(symbol,body,sha256_text(body),ts,ts) for symbol,body in
                 ((task_symbol,task),(handover_symbol,handover))])
    finally:
        conn.close()
    return {"symbol":PREFIX+root,"task":PREFIX+task_symbol,"handover":PREFIX+handover_symbol,"status":"created"}


def call(name,args):
    if not isinstance(args,dict):
        raise ValueError("Invalid arguments")
    if name == "memory_create_session":
        return create_session(args)
    if name in ("memory_create", "memory_replace"):
        return conditional_write(name, args)
    if name == "memory_list":
        return memory_list(args)
    if name == "memory_read":
        return read_memory(args.get("symbol"))
    if name in ("memory_write","sm.texts.save"):
        symbol = key(args.get("symbol")) if name == "memory_write" else args.get("symbol")
        body = args.get("text")
        if not isinstance(symbol,str) or not symbol or len(symbol)>512 or not isinstance(body,str):
            raise ValueError("Invalid symbol or text")
        if len(body.encode("utf-8")) > 2*1024*1024:
            raise ValueError("Text too large")
        cat, subcat, aliases = args.get("cat"),args.get("subcat"),args.get("aliases")
        if any(v is not None and not isinstance(v,str) for v in (cat,subcat)) or (aliases is not None and (not isinstance(aliases,list) or not all(isinstance(a,str) for a in aliases))):
            raise ValueError("Invalid metadata")
        result = save_text(SaveArgs(symbol,body,cat,subcat,aliases))
        if name == "memory_write":
            result["symbol"] = PREFIX+symbol
        return result
    if name == "memory_edit":
        current = read_memory(args.get("symbol"))
        before, after = args.get("old_text"),args.get("new_text")
        if not isinstance(before,str) or not before or not isinstance(after,str) or current["text"].count(before)!=1:
            raise ValueError("Expected exactly one matching old_text")
        body = current["text"].replace(before,after,1)
        if len(body.encode("utf-8"))>2*1024*1024:
            raise ValueError("Text too large")
        with sqlite3.connect(DB_PATH) as conn:
            cursor=conn.execute("UPDATE texts SET body=?,hash=?,ts_updated=? WHERE symbol=? AND hash=?",(body,sha256_text(body),now_iso(),key(current["symbol"]),current["hash"]))
            if cursor.rowcount!=1:
                raise ValueError("CONFLICT")
        return {"symbol":current["symbol"],"hash":sha256_text(body)}
    if name == "memory_search":
        query=args.get("query")
        if not isinstance(query,str) or not query:
            raise ValueError("Expected query")
        offset,limit=page(args)
        parent=key(args.get("symbol",PREFIX),True)
        prefix=parent+":" if parent else ""
        with sqlite3.connect(DB_PATH) as conn:
            rows=conn.execute("SELECT symbol FROM texts WHERE (symbol=? OR substr(symbol,1,?)=?) AND (instr(symbol,?)>0 OR instr(body,?)>0) ORDER BY symbol LIMIT ? OFFSET ?",(parent,len(prefix),prefix,query,query,limit+1,offset)).fetchall()
        return {"entries":[PREFIX+r[0] for r in rows[:limit]],"next_offset":offset+limit if len(rows)>limit else None}
    raise ValueError("Unknown tool")

def schema(name, required, optional=()):
    props={k:{"type":"string"} for k in required}
    for k,t in optional:
        props[k]={"type":t}
    return {"name":name,"description":name.replace("_"," ")+" using MCP#:SM: symbols","inputSchema":{"type":"object","properties":props,"required":required,"additionalProperties":False}}

PAGING=(("symbol","string"),("offset","integer"),("limit","integer"))
TOOLS=[schema("memory_create_session",["symbol","task","handover"]),schema("memory_create",["symbol","text"]),schema("memory_replace",["symbol","text","expected_hash"]),schema("memory_list",[],PAGING+(("recursive","boolean"),)),schema("memory_read",["symbol"]),schema("memory_write",["symbol","text"]),schema("memory_edit",["symbol","old_text","new_text"]),schema("memory_search",["query"],PAGING)]

def dispatch(data):
    method=data.get("method")
    params=data.get("params",{})
    if not isinstance(params,dict):
        raise ValueError("Invalid params")
    if method=="initialize":
        return {"protocolVersion":PROTOCOL_VERSION,"serverInfo":{"name":"sm-mcp","version":VERSION},"capabilities":{"tools":{},"resources":{}}}
    if method in ("ping","notifications/initialized"):
        return {}
    if method=="tools/list":
        return {"tools":TOOLS}
    if method=="tools/call":
        name=params.get("name")
        try:
            result=call(name,params.get("arguments",{}))
            if name=="sm.texts.save":
                return result
            return {"content":[{"type":"text","text":json.dumps(result,ensure_ascii=False)}]}
        except ValueError as exc:
            return {"isError":True,"content":[{"type":"text","text":str(exc)}]}
    if method=="resources/read":
        uri=params.get("uri","")
        base="resource://sm/v1/texts/"
        if not isinstance(uri,str) or not uri.startswith(base):
            raise ValueError("Invalid URI")
        symbol=unquote(uri[len(base):])
        result=read_memory(symbol if symbol.startswith(PREFIX) else PREFIX+symbol)
        return {"contents":[{"uri":uri,"type":"text","text":result["text"]}]}
    raise ValueError("Unknown method")

class Handler(BaseHTTPRequestHandler):
    timeout=10
    def do_POST(self):
        if self.path!="/mcp":
            self.send_error(404)
            return
        if self.headers.get("Host","").split(":")[0] not in ("localhost","127.0.0.1") or self.headers.get("Origin") or self.headers.get("Transfer-Encoding"):
            self.send_error(403)
            return
        try:
            lengths=self.headers.get_all("Content-Length",[])
            if len(lengths)!=1 or not 0<int(lengths[0])<=3*1024*1024:
                raise ValueError("Invalid length")
            raw=self.rfile.read(int(lengths[0]))
            if len(raw)!=int(lengths[0]):
                raise ValueError("Incomplete body")
            data=json.loads(raw)
            if not isinstance(data,dict):
                raise ValueError("Invalid request")
        except (ValueError,OSError):
            self.send_error(400)
            return
        try:
            result=dispatch(data)
            response={"jsonrpc":"2.0","id":data.get("id"),"result":result}
        except ValueError as exc:
            response={"jsonrpc":"2.0","id":data.get("id"),"error":{"code":-32602,"message":str(exc)}}
        except Exception:
            response={"jsonrpc":"2.0","id":data.get("id"),"error":{"code":-32603,"message":"Internal error"}}
        if "id" not in data:
            self.send_response(202)
            self.end_headers()
            return
        body=json.dumps(response,ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

def main():
    global DB_PATH
    parser=argparse.ArgumentParser()
    parser.add_argument("database",nargs="?",default="sm.db")
    parser.add_argument("port",nargs="?",type=int,default=9998)
    args=parser.parse_args()
    DB_PATH=args.database
    init_db()
    with HTTPServer(("127.0.0.1",args.port),Handler) as server:
        print(f"SymbolicMemoryMCP {VERSION}: {args.port}",flush=True)
        server.serve_forever()

if __name__=="__main__":
    main()

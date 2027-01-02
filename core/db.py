# db.py — RAW DATABASE LAYER (PostgreSQL Migration)
# ─────────────────────────────────────────────────────────────────
# This module owns all direct PostgreSQL operations via Supabase.
# No LLM calls. No prompt logic.
# ─────────────────────────────────────────────────────────────────

import os
import psycopg2
from psycopg2 import pool
import psycopg2.extras
from datetime import datetime, timedelta
import logging
from typing import Optional
from openai import OpenAI  # already in requirements.txt

logger = logging.getLogger(__name__)

# Constants for namespaces
NS_USER     = "user"
NS_TASK     = "task"
NS_SUBJECT  = "research"
NS_AGENT    = "agent"

DAILY_CALL_LIMIT = int(os.getenv("DAILY_CALL_LIMIT", 200))
DATABASE_URL = os.getenv("DATABASE_URL")

# Connection Pool Initialization
_pool = None

def _get_pool():
    global _pool
    if _pool is None:
        if not DATABASE_URL:
            raise ValueError("DATABASE_URL is required")
        _pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=1,
            maxconn=10,                        # was 50 — transaction pooler needs ≤ 10
            dsn=DATABASE_URL,
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=5,
            keepalives_count=3,
        )
        logger.info("PostgreSQL pool initialized (maxconn=10, transaction pooler)")
    return _pool

class DbConn:
    """Context manager for pool-based connections."""
    def __init__(self):
        self.conn = None

    def __enter__(self):
        self.conn = _get_pool().getconn()
        return self.conn

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.conn:
            if exc_type:
                self.conn.rollback()
            else:
                self.conn.commit()
            _get_pool().putconn(self.conn)

def initdb():
    with DbConn() as conn:
        with conn.cursor() as cur:
            # Enable vector extension
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            
            # ── 1. corememory ─────────────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS corememory (
                    namespace   TEXT      NOT NULL,
                    key         TEXT      NOT NULL,
                    value       TEXT      NOT NULL,
                    source      TEXT      NOT NULL DEFAULT 'agent_inferred',
                    confidence  REAL      NOT NULL DEFAULT 0.5,
                    project_id  TEXT,
                    session_id  TEXT,
                    expires_at  TIMESTAMP,
                    updated_at  TIMESTAMP NOT NULL DEFAULT NOW(),
                    embedding   vector(1536),
                    memory_type TEXT NOT NULL DEFAULT 'fact',
                    PRIMARY KEY (namespace, key)
                )
            """)
            cur.execute("ALTER TABLE corememory ENABLE ROW LEVEL SECURITY")

            # Migration: convert expires_at TEXT → TIMESTAMP for existing tables
            cur.execute("""
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='corememory'
                        AND column_name='expires_at'
                        AND data_type='text'
                    ) THEN
                        ALTER TABLE corememory
                            ALTER COLUMN expires_at TYPE TIMESTAMP
                            USING expires_at::TIMESTAMP;
                        ALTER TABLE corememory
                            ALTER COLUMN updated_at TYPE TIMESTAMP
                            USING updated_at::TIMESTAMP;
                    END IF;
                    -- Ensure DEFAULT NOW() is set (Fix for RC13)
                    ALTER TABLE corememory ALTER COLUMN updated_at SET DEFAULT NOW();
                END $$;
            """)

            # Migration: add embedding column if missing
            cur.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='corememory' AND column_name='embedding'
                    ) THEN
                        ALTER TABLE corememory ADD COLUMN embedding vector(1536);
                    END IF;
                END $$;
            """)

            # Migration: add memory_type column if missing (RC14)
            cur.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='corememory' AND column_name='memory_type'
                    ) THEN
                        ALTER TABLE corememory ADD COLUMN memory_type TEXT NOT NULL DEFAULT 'fact';
                    END IF;
                END $$;
            """)
            
            # ── 2. conversations ──────────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id         SERIAL PRIMARY KEY,
                    session_id TEXT      NOT NULL,
                    role       TEXT      NOT NULL,
                    content    TEXT      NOT NULL,
                    timestamp  TIMESTAMP NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("ALTER TABLE conversations ENABLE ROW LEVEL SECURITY")

            # Fix 3: index for fast history lookups
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_conversations_session_id
                ON conversations(session_id)
            """)

            # Migration: ensure conversations.timestamp is TIMESTAMP
            cur.execute("""
                DO $$
                BEGIN
                    IF (
                        SELECT data_type FROM information_schema.columns
                        WHERE table_name='conversations' AND column_name='timestamp'
                    ) = 'text' THEN
                        ALTER TABLE conversations
                            ALTER COLUMN timestamp TYPE TIMESTAMP
                            USING timestamp::TIMESTAMP;
                    END IF;
                    -- Ensure DEFAULT NOW() is set (Fix for RC13)
                    ALTER TABLE conversations ALTER COLUMN timestamp SET DEFAULT NOW();
                END $$;
            """)

            # ── 3. call_log ───────────────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS call_log (
                    id        SERIAL PRIMARY KEY,
                    date      TEXT      NOT NULL,
                    provider  TEXT      NOT NULL,
                    timestamp TIMESTAMP NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("ALTER TABLE call_log ENABLE ROW LEVEL SECURITY")

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_call_log_date
                ON call_log(date)
            """)

            # Migration: ensure call_log.timestamp is TIMESTAMP
            cur.execute("""
                DO $$
                BEGIN
                    IF (
                        SELECT data_type FROM information_schema.columns
                        WHERE table_name='call_log' AND column_name='timestamp'
                    ) = 'text' THEN
                        ALTER TABLE call_log
                            ALTER COLUMN timestamp TYPE TIMESTAMP
                            USING timestamp::TIMESTAMP;
                    END IF;
                    -- Ensure DEFAULT NOW() is set (Fix for RC13)
                    ALTER TABLE call_log ALTER COLUMN timestamp SET DEFAULT NOW();
                END $$;
            """)
            
            # ── 4. search_cache ───────────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS search_cache (
                    id        SERIAL    PRIMARY KEY,
                    query_key TEXT      NOT NULL UNIQUE,
                    result    TEXT      NOT NULL,
                    cached_at TIMESTAMP NOT NULL DEFAULT NOW()
                 )
            """)
            cur.execute("ALTER TABLE search_cache ENABLE ROW LEVEL SECURITY")

            # Migration: ensure search_cache.cached_at is TIMESTAMP
            cur.execute("""
                DO $$
                BEGIN
                    IF (
                        SELECT data_type FROM information_schema.columns
                        WHERE table_name='search_cache' AND column_name='cached_at'
                    ) = 'text' THEN
                        ALTER TABLE search_cache
                            ALTER COLUMN cached_at TYPE TIMESTAMP
                            USING cached_at::TIMESTAMP;
                    END IF;
                    -- Ensure DEFAULT NOW() is set (Fix for RC13)
                    ALTER TABLE search_cache ALTER COLUMN cached_at SET DEFAULT NOW();
                END $$;
            """)

            # ── 5. session_names ──────────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS session_names (
                    session_id TEXT      PRIMARY KEY,
                    name       TEXT      NOT NULL,
                    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("ALTER TABLE session_names ENABLE ROW LEVEL SECURITY")

            # Migration: ensure session_names.updated_at is TIMESTAMP
            cur.execute("""
                DO $$
                BEGIN
                    IF (
                        SELECT data_type FROM information_schema.columns
                        WHERE table_name='session_names' AND column_name='updated_at'
                    ) = 'text' THEN
                        ALTER TABLE session_names
                            ALTER COLUMN updated_at TYPE TIMESTAMP
                            USING updated_at::TIMESTAMP;
                    END IF;
                END $$;
            """)
            
            # ── 6. sessionsummaries ───────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sessionsummaries (
                    session_id   TEXT      PRIMARY KEY,
                    summary_text TEXT      NOT NULL,
                    updated_at   TIMESTAMP NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("ALTER TABLE sessionsummaries ENABLE ROW LEVEL SECURITY")

            # Migration: ensure sessionsummaries.updated_at is TIMESTAMP
            cur.execute("""
                DO $$
                BEGIN
                    IF (
                        SELECT data_type FROM information_schema.columns
                        WHERE table_name='sessionsummaries' AND column_name='updated_at'
                    ) = 'text' THEN
                        ALTER TABLE sessionsummaries
                            ALTER COLUMN updated_at TYPE TIMESTAMP
                            USING updated_at::TIMESTAMP;
                    END IF;
                END $$;
            """)

            # ── 7. active_tasks ───────────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS active_tasks (
                    session_id  TEXT      PRIMARY KEY,
                    task_type   TEXT      NOT NULL,
                    task_input  TEXT      NOT NULL,
                    task_status TEXT      NOT NULL,
                    updated_at  TIMESTAMP NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("ALTER TABLE active_tasks ENABLE ROW LEVEL SECURITY")

            # ── 8. llm_traces (Centralized in initdb) ─────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS llm_traces (
                    id         SERIAL    PRIMARY KEY,
                    ts         TIMESTAMP NOT NULL DEFAULT NOW(),
                    task_type  TEXT      NOT NULL,
                    provider   TEXT      NOT NULL,
                    test_mode  BOOLEAN   NOT NULL,
                    input_msgs TEXT      NOT NULL,
                    response   TEXT      NOT NULL,
                    latency_s  REAL                -- ← RC19: Latency tracking
                )
            """)
            cur.execute("ALTER TABLE llm_traces ENABLE ROW LEVEL SECURITY")

            # Migration: add latency_s column if missing (RC19)
            cur.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='llm_traces' AND column_name='latency_s'
                    ) THEN
                        ALTER TABLE llm_traces ADD COLUMN latency_s REAL;
                    END IF;
                END $$;
            """)

            # ── 9. telegram_updates (webhook dedupe; also created lazily
            #    in claim_telegram_update, declared here so retention
            #    cleanup can rely on it existing) ─────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS telegram_updates (
                    update_id BIGINT PRIMARY KEY,
                    seen_at   TIMESTAMP NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("ALTER TABLE telegram_updates ENABLE ROW LEVEL SECURITY")

            # Retention-cleanup indexes: deletes filter on these columns.
            # Plain CREATE INDEX (not CONCURRENTLY, which cannot run in
            # this init transaction): first build takes a brief write
            # lock; these tables are small, and IF NOT EXISTS makes
            # every later startup a no-op.
            # RLS note: every table above ENABLEs ROW LEVEL SECURITY
            # with no policy. That is safe only while the app connects
            # as the table owner (owners bypass RLS). If DATABASE_URL
            # ever moves to a restricted role, retention deletes will
            # fail per table and be logged by purge_retention, never
            # silently succeed; add a policy for that role first.
            cur.execute("CREATE INDEX IF NOT EXISTS idx_llm_traces_ts "
                        "ON llm_traces(ts)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_call_log_timestamp "
                        "ON call_log(timestamp)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_telegram_updates_seen_at "
                        "ON telegram_updates(seen_at)")
            # Partial: retention only ever scans stale 'pending' rows.
            cur.execute("CREATE INDEX IF NOT EXISTS "
                        "idx_active_tasks_pending_updated "
                        "ON active_tasks(updated_at) "
                        "WHERE task_status = 'pending'")

            # RC17: HNSW vector index
            cur.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_indexes
                        WHERE tablename = 'corememory'
                        AND indexname = 'idx_corememory_embedding'
                    ) THEN
                        EXECUTE 'CREATE INDEX idx_corememory_embedding
                                 ON corememory
                                 USING hnsw (embedding vector_cosine_ops)
                                 WITH (m = 16, ef_construction = 64)';
                        RAISE NOTICE 'HNSW index created on corememory';
                    END IF;
                END $$;
            """)
    logger.info("PostgreSQL database initialized successfully")

# ── Embeddings and Semantic Search ──────────────────────────────────────────

def _embed(text: str) -> list[float]:
    """Embed text using OpenAI text-embedding-3-small ($0.02/MTok — near-zero cost)."""
    # Use OpenAI directly if key is available, else fallback to OpenRouter
    api_key = os.environ.get("OPENAI_API_KEY")
    client = None
    
    if api_key:
        client = OpenAI(api_key=api_key)
        model = "text-embedding-3-small"
    else:
        # Fallback to OpenRouter
        or_key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
        if or_key:
            client = OpenAI(
                base_url="https://openrouter.ai/api/v1",
                api_key=or_key
            )
            model = "openai/text-embedding-3-small"
        
    if not client:
        raise ValueError("No API key available for embeddings (OPENAI_API_KEY or OPENROUTER_API_KEY)")

    resp = client.embeddings.create(
        model=model,
        input=text[:2000]  # cap to avoid token errors
    )
    return resp.data[0].embedding

def search_memory_semantic(query: str, limit: int = 6, namespaces: list[str] = None, memory_types: list[str] = None) -> list[dict]:
    """
    Return top-k corememory rows most similar to query.
    Falls back to full scan if no embeddings exist yet (cold start).
    """
    try:
        vec = _embed(query)
        vec_str = "[" + ",".join(str(x) for x in vec) + "]"
        ns_filter = ""
        type_filter = ""
        params = [vec_str, limit]
        
        if namespaces:
            ns_filter = "AND namespace = ANY(%s)"
            params = [namespaces, vec_str, limit]
            
        if memory_types:
            type_filter = "AND memory_type = ANY(%s)"
            # Insert at the beginning of params to match query structure
            if namespaces:
                params = [namespaces, memory_types, vec_str, limit]
            else:
                params = [memory_types, vec_str, limit]
            
        with DbConn() as conn:
            # Use RealDictCursor to match the existing dict return pattern
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(f"""
                    SELECT namespace, key, value, confidence, source, expires_at, memory_type
                    FROM corememory
                    WHERE (expires_at IS NULL OR expires_at > NOW())
                    {ns_filter}
                    {type_filter}
                    ORDER BY embedding <=> %s::vector
                    LIMIT %s
                """, params)
                return [dict(r) for r in cur.fetchall()]
    except Exception as e:
        logger.warning(f"Semantic search failed, falling back to full scan: {e}")
        return get_core_memory(namespace=namespaces[0] if namespaces and len(namespaces) == 1 else None)

def upsert_memory_with_embedding(namespace, key, value, source, confidence,
                                  session_id=None, expires_days=None, memory_type="fact") -> bool:
    """Write a memory fact AND its embedding in one call."""
    # First do the normal write
    success = update_core_memory(namespace, key, value, source, confidence,
                                  session_id=session_id, expires_days=expires_days, memory_type=memory_type)
    if not success:
        return False
        
    # Then backfill embedding asynchronously
    import threading
    def _embed_and_store():
        try:
            vec = _embed(f"{namespace}:{key} = {value}")
            vec_str = "[" + ",".join(str(x) for x in vec) + "]"
            with DbConn() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        UPDATE corememory SET embedding = %s::vector
                        WHERE namespace = %s AND key = %s
                    """, (vec_str, namespace, key))
        except Exception as e:
            logger.warning(f"Embedding backfill failed for {namespace}:{key}: {e}")
            
    threading.Thread(target=_embed_and_store, daemon=True).start()
    return True

# ── Core Memory ──────────────────────────────────────────────────────────────

def delete_core_memory(namespace: str, key: str) -> bool:
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM corememory WHERE namespace = %s AND key = %s",
                (namespace, key)
            )
            return cur.rowcount > 0

def update_core_memory(
    namespace: str,
    key: str,
    value: str,
    source: str = "agent_inferred",
    confidence: float = 0.5,
    project_id: Optional[str] = None,
    session_id: Optional[str] = None,
    expires_days: Optional[int] = None,
    memory_type: str = "fact",
) -> bool:
    if namespace == NS_AGENT or namespace == "agent":
        return False

    if namespace == NS_USER and (confidence < 0.85 or source == "agent_inferred"):
        return False

    expires_at = None
    if expires_days:
        expires_at = datetime.now() + timedelta(days=expires_days)   # ← no .isoformat()
    elif namespace == NS_TASK:
        expires_at = datetime.now() + timedelta(days=7)              # ← no .isoformat()

    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO corememory
                    (namespace, key, value, source, confidence, project_id, session_id, expires_at, memory_type)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (namespace, key) DO UPDATE SET
                    value       = CASE WHEN EXCLUDED.confidence >= corememory.confidence
                                       THEN EXCLUDED.value ELSE corememory.value END,
                    confidence  = GREATEST(EXCLUDED.confidence, corememory.confidence),
                    source      = EXCLUDED.source,
                    expires_at  = EXCLUDED.expires_at,
                    memory_type = EXCLUDED.memory_type,
                    updated_at  = NOW()
            """, (namespace, key, value, source, confidence, project_id,
                  session_id, expires_at, memory_type))
    return True

def get_core_memory(namespace: Optional[str] = None) -> list[dict]:
    with DbConn() as conn:
        with conn.cursor() as cur:
            if namespace:
                cur.execute(
                    "SELECT namespace, key, value, confidence, source, expires_at, memory_type "
                    "FROM corememory WHERE namespace = %s ORDER BY key",
                    (namespace,)
                )
            else:
                cur.execute(
                    "SELECT namespace, key, value, confidence, source, expires_at, memory_type "
                    "FROM corememory ORDER BY namespace, key"
                )
            rows = cur.fetchall()
            return [
                {"namespace": r[0], "key": r[1], "value": r[2],
                 "confidence": r[3], "source": r[4], "expires_at": r[5],
                 "memory_type": r[6]}
                for r in rows
            ]

def purge_expired_memory():
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM corememory WHERE expires_at IS NOT NULL AND expires_at < NOW()",
            )
            count = cur.rowcount
            if count:
                logger.info(f"Purged {count} expired memory entries.")

# ── Sessions ──────────────────────────────────────────────────────────────────

def get_session_summary(session_id: str) -> str:
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT summary_text FROM sessionsummaries WHERE session_id=%s", (session_id,))
            row = cur.fetchone()
            return row[0] if row else ""

def save_session_summary(session_id: str, summary_text: str):
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO sessionsummaries (session_id, summary_text, updated_at)
                VALUES (%s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (session_id) DO UPDATE SET 
                    summary_text = EXCLUDED.summary_text,
                    updated_at = CURRENT_TIMESTAMP
            """, (session_id, summary_text))

# ── Call logging ──────────────────────────────────────────────────────────────

def log_call(provider: str):
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO call_log (date, provider) VALUES (%s, %s)",
                (datetime.now().strftime("%Y-%m-%d"), provider),
            )

def daily_call_count() -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM call_log WHERE date=%s", (today,))
            row = cur.fetchone()
            return row[0] if row else 0

def is_over_daily_limit() -> bool:
    return daily_call_count() >= DAILY_CALL_LIMIT

# ── Conversation storage ──────────────────────────────────────────────────────

def save_message(session_id: str, role: str, content: str):
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO conversations (session_id, role, content) VALUES (%s, %s, %s)",
                (session_id, role, content),
            )

def load_history(session_id: str, limit: int):
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT role, content FROM conversations WHERE session_id=%s ORDER BY id DESC LIMIT %s",
                (session_id, limit),
            )
            rows = cur.fetchall()
            return [{"role": r, "content": c} for r, c in reversed(rows)]

def load_recent_messages(session_id: str, limit: int = 16):
    """Recent messages with timestamps, oldest first — the continuity
    block reads these on every turn so context survives sleep."""
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT role, content, timestamp FROM conversations "
                "WHERE session_id=%s ORDER BY id DESC LIMIT %s",
                (session_id, limit),
            )
            rows = cur.fetchall()
            return [{"role": r, "content": c,
                     "timestamp": ts.strftime("%d.%m %H:%M") if ts else ""}
                    for r, c, ts in reversed(rows)]

def claim_telegram_update(update_id: int) -> bool:
    """Persistent webhook dedupe. The in-memory seen-set dies with the
    process, so a redelivery after Render sleep ran the task twice.
    Returns True the first time an update_id is claimed."""
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS telegram_updates ("
                "update_id BIGINT PRIMARY KEY, "
                "seen_at TIMESTAMP NOT NULL DEFAULT NOW())"
            )
            cur.execute(
                "INSERT INTO telegram_updates (update_id) VALUES (%s) "
                "ON CONFLICT (update_id) DO NOTHING RETURNING update_id",
                (update_id,),
            )
            return cur.fetchone() is not None

def _delete_oldest_messages(session_id: str, count: int):
    """Delete oldest messages for a session to prevent context overflow."""
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                DELETE FROM conversations WHERE id IN (
                    SELECT id FROM conversations
                    WHERE session_id = %s
                    ORDER BY id ASC LIMIT %s
                )
            """, (session_id, count))

def list_sessions(limit: int = 15):
    with DbConn() as conn:
        with conn.cursor() as cur:
            # PostgreSQL requires an aggregate or GROUP BY for complex DISTINCT ORDER BY
            cur.execute("""
                SELECT session_id FROM (
                    SELECT session_id, max(id) as max_id 
                    FROM conversations 
                    GROUP BY session_id
                ) AS sub
                ORDER BY max_id DESC 
                LIMIT %s
            """, (limit,))
            rows = cur.fetchall()
            return [r[0] for r in rows]

def delete_session(session_id: str):
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM conversations      WHERE session_id=%s", (session_id,))
            cur.execute("DELETE FROM session_names      WHERE session_id=%s", (session_id,))
            cur.execute("DELETE FROM sessionsummaries   WHERE session_id=%s", (session_id,))  # ← new
            cur.execute("DELETE FROM active_tasks       WHERE session_id=%s", (session_id,))  # ← new

# ── Session naming ────────────────────────────────────────────────────────────

def save_session_name(session_id: str, name: str):
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO session_names (session_id, name)
                VALUES (%s, %s)
                ON CONFLICT (session_id) DO UPDATE SET 
                    name = EXCLUDED.name, 
                    updated_at = NOW()
            """, (session_id, name))

def get_session_name(session_id: str) -> str | None:
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name FROM session_names WHERE session_id=%s", (session_id,))
            row = cur.fetchone()
            return row[0] if row else None

def get_all_session_names(session_ids: list[str]) -> dict[str, str]:
    if not session_ids:
        return {}
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT session_id, name FROM session_names WHERE session_id = ANY(%s)",
                (session_ids,)
            )
            rows = cur.fetchall()
            return {r[0]: r[1] for r in rows}

# ── Search / scrape cache ─────────────────────────────────────────────────────

def get_cached_search(query: str, ttl_hours: int = 1) -> str | None:
    key = query.strip().lower()
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT result FROM search_cache
                WHERE query_key = %s
                AND cached_at > NOW() - INTERVAL '1 hour' * %s
            """, (key, ttl_hours))
            row = cur.fetchone()
            return row[0] if row else None   # ← no manual datetime math needed

def save_cached_search(query: str, result: str):
    key = query.strip().lower()
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO search_cache (query_key, result, cached_at)
                VALUES (%s, %s, NOW())                  -- ← NOW() instead of Python string
                ON CONFLICT (query_key) DO UPDATE SET
                    result    = EXCLUDED.result,
                    cached_at = NOW()
            """, (key, result))

def purge_expired_cache(ttl_hours: int = 24):
    with DbConn() as conn:
        with conn.cursor() as cur:
            # Postgres interval math
            cur.execute(
                "DELETE FROM search_cache WHERE cached_at < NOW() - INTERVAL '1 hour' * %s",
                (ttl_hours,)
            )

# ── Retention cleanup (unbounded log/dedupe tables) ────────────────────────
# llm_traces, call_log and telegram_updates only ever grew: every model
# call, every answer and every Telegram update added a row forever.
# Retention windows (Ruslana, 31.12.2026): traces 30 days, call_log
# 90 days, telegram dedupe 30 days (Telegram itself redelivers for at
# most ~24h, so 30 days is far beyond any duplicate risk).
# active_tasks: only 'pending' rows untouched for 30+ days are stale —
# a HITL resume days later must never lose its saved task.
RETENTION_DAYS = {
    "llm_traces": 30,
    "call_log": 90,
    "telegram_updates": 30,
    "active_tasks": 30,
}
RETENTION_BATCH = 10000  # per table per startup; next wake continues

# Predicates only; purge_retention wraps them in a ctid-bounded DELETE
# (or a bounded COUNT in dry-run). call_log has two variants because
# its `date` column type decides the comparison: the schema declared
# in initdb is `date TEXT NOT NULL` and log_call writes
# strftime("%Y-%m-%d"), so text comparison against TO_CHAR(...) is
# correct for that schema (ISO dates sort lexicographically), while a
# pre-existing DATE column (CREATE TABLE IF NOT EXISTS would not have
# converted it) needs `date < CURRENT_DATE - %s` — comparing DATE to
# TO_CHAR text raises "operator does not exist: date < text" and the
# table would be skipped every startup. purge_retention therefore
# reads the real column type from information_schema and picks the
# variant; an unexpected type skips call_log with a warning (failed,
# not empty) instead of guessing.
_RETENTION_PREDICATE = {
    "llm_traces": "ts < NOW() - INTERVAL '1 day' * %s",
    # Both the timestamp AND the date must be old, so a legacy row
    # with a backfilled timestamp can never delete a recent counted call.
    "call_log_text": ("timestamp < NOW() - INTERVAL '1 day' * %s "
                      "AND date < TO_CHAR(CURRENT_DATE - %s, 'YYYY-MM-DD')"),
    "call_log_date": ("timestamp < NOW() - INTERVAL '1 day' * %s "
                      "AND date < CURRENT_DATE - %s"),
    "telegram_updates": "seen_at < NOW() - INTERVAL '1 day' * %s",
    # Policy, explicit: a pending HITL task untouched for 30+ days is
    # deleted. "Resume days later" inside 30 days is safe; a resume
    # after 30+ days of silence is not (Ruslana's window, 31.12.2026).
    "active_tasks": ("task_status = 'pending' "
                     "AND updated_at < NOW() - INTERVAL '1 day' * %s"),
}


def _call_log_predicate(cur) -> str | None:
    """Pick the call_log predicate for the live `date` column type."""
    cur.execute(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_name='call_log' AND column_name='date'")
    row = cur.fetchone()
    data_type = row[0] if row else None
    if data_type in ("text", "character varying", "character"):
        return _RETENTION_PREDICATE["call_log_text"]
    if data_type == "date":
        return _RETENTION_PREDICATE["call_log_date"]
    logger.warning("Retention: call_log.date type %r unexpected, "
                   "call_log skipped (not treated as empty)", data_type)
    return None


def purge_retention(days: dict | None = None,
                    batch: int = RETENTION_BATCH,
                    dry_run: bool = False) -> dict:
    """Delete rows past their retention window. Returns {table: deleted}.

    Each table runs in its own transaction: one failing table (e.g. not
    created yet on an old database) is logged and skipped, never blocks
    the others and never crashes startup.

    dry_run=True deletes nothing: it counts, per table, the bounded
    batch a real run would delete next and logs it as an audit line,
    so the effect can be checked before trusting the windows.
    """
    if isinstance(batch, bool) or not isinstance(batch, int) or batch <= 0:
        logger.warning("Retention: bad batch %r, nothing deleted", batch)
        return {table: 0 for table in RETENTION_DAYS}
    windows = {**RETENTION_DAYS, **(days or {})}
    deleted = {}
    for table in RETENTION_DAYS:
        window = windows[table]
        if isinstance(window, bool) or not isinstance(window, int) \
                or window <= 0:
            logger.warning("Retention: bad window for %s: %r, skipped",
                           table, window)
            deleted[table] = 0
            continue
        try:
            with DbConn() as conn:
                with conn.cursor() as cur:
                    if table == "call_log":
                        predicate = _call_log_predicate(cur)
                        if predicate is None:
                            deleted[table] = 0
                            continue
                        params = (window, window, batch)
                    else:
                        predicate = _RETENTION_PREDICATE[table]
                        params = (window, batch)
                    # ctid subquery = bounded batch, no long table lock.
                    bounded = (f"SELECT ctid FROM {table} "
                               f"WHERE {predicate} LIMIT %s")
                    if dry_run:
                        cur.execute(
                            f"SELECT COUNT(*) FROM ({bounded}) AS batch",
                            params)
                        row = cur.fetchone()
                        deleted[table] = row[0] if row else 0
                    else:
                        cur.execute(
                            f"DELETE FROM {table} WHERE ctid IN ({bounded})",
                            params)
                        deleted[table] = cur.rowcount
        except Exception as e:
            logger.warning("Retention cleanup failed for %s: %s", table, e)
            deleted[table] = 0
    total = sum(deleted.values())
    # Audit line every run, including zero: "ran, nothing to delete"
    # must be distinguishable from "never ran / silently failed".
    logger.info("Retention cleanup %s %s rows: %s",
                "dry-run would delete" if dry_run else "deleted",
                total, deleted)
    return deleted

# ── HITL: Task Management ──────────────────────────────────────────────────────

def save_active_task(session_id: str, task_type: str, task_input: dict):
    import json
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO active_tasks (session_id, task_type, task_input, task_status, updated_at)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (session_id) DO UPDATE SET
                    task_type = EXCLUDED.task_type,
                    task_input = EXCLUDED.task_input,
                    task_status = EXCLUDED.task_status,
                    updated_at = CURRENT_TIMESTAMP
            """, (session_id, task_type, json.dumps(task_input), "pending"))

def get_active_task(session_id: str) -> Optional[dict]:
    import json
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT task_type, task_input, task_status FROM active_tasks WHERE session_id=%s", (session_id,))
            row = cur.fetchone()
            if row:
                return {
                    "task_type":   row[0],
                    "task_input":  json.loads(row[1]),
                    "task_status": row[2],
                }
            return None

def clear_active_task(session_id: str):
    with DbConn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM active_tasks WHERE session_id=%s", (session_id,))

def ensure_embedding_column() -> bool:
    """
    Idempotent migration guard — runs AFTER initdb() in a fresh connection.
    The vector extension must already be committed for vector(1536) to resolve.
    Called from main.py startup, separate from initdb().
    """
    try:
        with DbConn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT COUNT(*) FROM information_schema.columns
                    WHERE table_name = 'corememory' AND column_name = 'embedding'
                """)
                exists = cur.fetchone()[0]
                if not exists:
                    cur.execute(
                        "ALTER TABLE corememory ADD COLUMN embedding vector(1536)"
                    )
                    logger.info("Migration applied: embedding column added to corememory")
                    return True
        return False
    except Exception as e:
        logger.error("ensure_embedding_column failed: %s", e)
        return False

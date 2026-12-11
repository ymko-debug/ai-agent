# scripts/diag_db.py
import sys, os, psycopg2
# Ensure project root is in path
sys.path.append(os.getcwd())

from core.db import DbConn

def main():
    try:
        with DbConn() as conn:
            with conn.cursor() as cur:
                print("--- [TABLE LIST] ---")
                cur.execute("""
                    SELECT table_name 
                    FROM information_schema.tables 
                    WHERE table_schema = 'public'
                """)
                tables = [r[0] for r in cur.fetchall()]
                for t in tables:
                    print(f"  {t}")
                
                if "call_log" in tables:
                    print("\n--- [COLUMNS: call_log] ---")
                    cur.execute("""
                        SELECT column_name, data_type, is_nullable, column_default
                        FROM information_schema.columns
                        WHERE table_name = 'call_log'
                    """)
                    for r in cur.fetchall():
                        print(f"  {r[0]}: {r[1]} (Nullable: {r[2]}, Default: {r[3]})")
                
                    cur.execute("""
                        SELECT column_name, data_type, is_nullable, column_default
                        FROM information_schema.columns
                        WHERE table_name = 'corememory'
                    """)
                    for r in cur.fetchall():
                        print(f"  {r[0]}: {r[1]} (Nullable: {r[2]}, Default: {r[3]})")
                
                if "ll_log" in tables:
                    print("\n--- [COLUMNS: ll_log] ---")
                    cur.execute("""
                        SELECT column_name, data_type, is_nullable
                        FROM information_schema.columns
                        WHERE table_name = 'll_log'
                    """)
                    for r in cur.fetchall():
                        print(f"  {r[0]}: {r[1]} (Nullable: {r[2]})")
                        
    except Exception as e:
        print(f"  ERROR: {e}")

if __name__ == "__main__":
    main()

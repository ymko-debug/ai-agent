# run_all_tests.py
import os
from dotenv import load_dotenv
import subprocess
import sys

def run_script(name):
    print(f"\n🚀 Running {name}...")
    my_env = os.environ.copy()
    my_env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run([sys.executable, name], capture_output=True, text=True, encoding='utf-8', env=my_env)
    print(result.stdout)
    if result.stderr:
        print(f"ERRORS in {name}:\n{result.stderr}")
    return result.returncode

if __name__ == "__main__":
    load_dotenv()
    
    # Layer 1
    if run_script("test_boot.py") != 0:
        print("❌ Layer 1 failed. Aborting.")
        sys.exit(1)
        
    # Layer 2
    if run_script("test_units.py") != 0:
        print("❌ Layer 2 failed. Aborting.")
        sys.exit(1)
        
    # Layer 3 (Skip if no DB_URL)
    if not os.getenv("DATABASE_URL"):
        print("\n── Layer 3: Integration Tests ──")
        print("⚠️  Skipping Layer 3: DATABASE_URL not set.")
    else:
        if run_script("test_integration.py") != 0:
            print("❌ Layer 3 failed. Aborting.")
            sys.exit(1)
            
    # Layer 4
    if run_script("test_providers.py") != 0:
        print("❌ Layer 4 failed. Aborting.")
        sys.exit(1)
        
    print("\n🎉 ALL APPLICABLE LAYERS PASSED")

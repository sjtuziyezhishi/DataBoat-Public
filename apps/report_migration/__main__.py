"""Use the formal migration entry point without changing its contracts."""
import runpy
from pathlib import Path

def main():
    runpy.run_path(str(Path(__file__).resolve().parents[2] / 'scripts/generate_report.py'), run_name='__main__')

if __name__ == '__main__':
    main()

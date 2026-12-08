"""Run the authenticated portal with a private config and an immutable site."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.review.runtime import main
if __name__=='__main__':main()

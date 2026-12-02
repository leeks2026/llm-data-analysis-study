"""Execute the analysis notebook once from the project root and save outputs."""
from pathlib import Path
import nbformat
from nbclient import NotebookClient

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "notebooks/03_서울_지하철_강수_최종분석.ipynb"
notebook = nbformat.read(PATH, as_version=4)
NotebookClient(notebook, timeout=600, kernel_name="python3", resources={"metadata": {"path": str(ROOT)}}).execute()
nbformat.write(notebook, PATH)
print("Executed notebook:", PATH)

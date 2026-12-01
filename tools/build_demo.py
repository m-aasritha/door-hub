"""Build demo/door-hub-demo.html: the real UI (static/*) + an in-browser mock backend, one self-contained file."""
import json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import google  # noqa: E402
from app.menu import menu_for  # noqa: E402

from app import config  # noqa: E402

rests = [google._finish(r, None) for r in google._demo_restaurants()]  # adds cover image, tags, eta
for r in rests:
    r["distance_m"] = 0
data = {"restaurants": rests, "menus": {r["place_id"]: menu_for(r["place_id"]) for r in rests},
        "default_location": config.DEFAULT_LOCATION}

html = (ROOT / "static/index.html").read_text()
css = (ROOT / "static/style.css").read_text()
app = (ROOT / "static/app.js").read_text()
mock = (ROOT / "tools/mock_backend.js").read_text().replace("__DATA__", json.dumps(data))
html = html.replace('<link rel="stylesheet" href="/style.css">', f"<style>\n{css}\n</style>")
html = html.replace('<script src="/app.js"></script>',
                    f"<script>\n{mock}\n</script>\n<script>\n{app}\n</script>")
html = html.replace("<title>Door Hub – Food Delivery</title>", "<title>Door Hub – Demo</title>")
out = ROOT / "demo/door-hub-demo.html"
out.write_text(html)
print("wrote", out, len(html) // 1024, "KB")

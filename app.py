"""Flask web UI: add URLs and browse what was scraped.

Usage: python app.py   then open http://127.0.0.1:5000
"""
import json
import os
import secrets

from flask import Flask, abort, flash, redirect, render_template_string, request, session, url_for

from crawler import normalize_url
from migrate import connect

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)

LAYOUT = """<!doctype html>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Web Crawler</title>
<style>
 body{font:15px system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem}
 table{width:100%;border-collapse:collapse} td,th{border-bottom:1px solid #ddd;padding:.4rem;text-align:left}
 td{overflow-wrap:anywhere} input[type=url]{width:100%;padding:.5rem} pre{white-space:pre-wrap}
</style>
<h1><a href="{{ url_for('index') }}">Web Crawler</a></h1>
{% for message in get_flashed_messages() %}<p><b>{{ message }}</b></p>{% endfor %}
"""

INDEX = LAYOUT + """
<form method="post" action="{{ url_for('add') }}">
  <input type="hidden" name="csrf" value="{{ csrf }}">
  <p><input type="url" name="url" placeholder="https://example.com" required></p>
  <p>Depth <input type="number" name="max_depth" value="1" min="0" max="3">
     Max pages <input type="number" name="max_pages" value="200" min="1" max="1000">
     <label><input type="checkbox" name="same_domain"> Same domain only</label>
     <button>Add URL</button></p>
</form>
<table><tr><th>#</th><th>URL</th><th>Status</th><th>Pages</th></tr>
{% for j in jobs %}
<tr><td>{{ j.id }}</td><td><a href="{{ url_for('job', job_id=j.id) }}">{{ j.start_url }}</a></td>
<td>{{ j.status }}{% if j.error %}: {{ j.error }}{% endif %}</td><td>{{ j.pages }}</td></tr>
{% endfor %}
</table>"""

JOB = LAYOUT + """
{% if job.status in ('queued', 'running') %}<meta http-equiv="refresh" content="3">{% endif %}
<h2>Job {{ job.id }}: {{ job.status }}</h2><p>{{ job.start_url }}</p>
<p>Page {{ page_no }}
{% if page_no > 1 %}<a href="?page={{ page_no - 1 }}">Previous</a>{% endif %}
{% if has_next %}<a href="?page={{ page_no + 1 }}">Next</a>{% endif %}</p>
<table><tr><th>Depth</th><th>HTTP</th><th>URL</th><th>Title / error</th></tr>
{% for p in pages %}
<tr><td>{{ p.depth }}</td><td>{{ p.status_code or '-' }}</td>
<td><a href="{{ url_for('page', page_id=p.id) }}">{{ p.url }}</a></td>
<td>{{ p.error or p.title or '' }}</td></tr>
{% endfor %}
</table>"""

PAGE = LAYOUT + """
<p><a href="{{ url_for('job', job_id=page.job_id) }}">Back to job</a></p>
<h2>{{ page.title or '(no title)' }}</h2><p>{{ page.url }}</p>
<p>HTTP {{ page.status_code or '-' }} {{ page.content_type or '' }}</p>
<p>{{ page.description or page.error or '' }}</p>
<h3>Links ({{ links|length }})</h3><ul>{% for link in links %}<li>{{ link }}</li>{% endfor %}</ul>
<h3>Text</h3><pre>{{ page.text_content or '' }}</pre>
<h3>HTML source</h3><pre>{{ page.html or '' }}</pre>"""


def query(sql, args=()):
    db = connect()
    with db, db.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def csrf_token():
    return session.setdefault("csrf", secrets.token_hex(16))


@app.get("/")
def index():
    jobs = query(
        "SELECT j.*, (SELECT COUNT(*) FROM pages p WHERE p.job_id=j.id) AS pages "
        "FROM jobs j ORDER BY j.id DESC LIMIT 100"
    )
    return render_template_string(INDEX, jobs=jobs, csrf=csrf_token())


@app.post("/add")
def add():
    if not secrets.compare_digest(request.form.get("csrf", "").encode(), csrf_token().encode()):
        abort(400, "Invalid form token. Reload the page and try again.")
    url = normalize_url(request.form.get("url", ""))
    max_depth = request.form.get("max_depth", 1, type=int)
    max_pages = request.form.get("max_pages", 200, type=int)
    if not url or not 0 <= max_depth <= 3 or not 1 <= max_pages <= 1000:
        flash("Enter a valid http(s) URL, depth 0-3 and max pages 1-1000.")
        return redirect(url_for("index"))
    query(
        "INSERT INTO jobs (start_url, max_depth, max_pages, same_domain) VALUES (%s,%s,%s,%s)",
        (url, max_depth, max_pages, "same_domain" in request.form),
    )
    flash("URL added to the queue.")
    return redirect(url_for("index"))


@app.get("/jobs/<int:job_id>")
def job(job_id):
    rows = query("SELECT * FROM jobs WHERE id=%s", (job_id,))
    if not rows:
        abort(404)
    page_no = max(request.args.get("page", 1, type=int), 1)
    pages = query(
        "SELECT id, url, depth, status_code, title, error FROM pages "
        "WHERE job_id=%s ORDER BY id LIMIT 101 OFFSET %s",
        (job_id, (page_no - 1) * 100),
    )
    return render_template_string(JOB, job=rows[0], pages=pages[:100],
                                  page_no=page_no, has_next=len(pages) > 100)


@app.get("/pages/<int:page_id>")
def page(page_id):
    rows = query("SELECT * FROM pages WHERE id=%s", (page_id,))
    if not rows:
        abort(404)
    return render_template_string(PAGE, page=rows[0],
                                  links=json.loads(rows[0]["links"] or "[]"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)

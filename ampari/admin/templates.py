"""Jinja2 templates for the admin UI, loaded from in-memory strings."""

from __future__ import annotations

from jinja2 import DictLoader, Environment, select_autoescape

_LAYOUT = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>ampari admin</title>
<style>
 body{font-family:system-ui,sans-serif;margin:2rem;max-width:60rem}
 nav a{margin-right:1rem} table{border-collapse:collapse;width:100%}
 th,td{border:1px solid #ccc;padding:.4rem .6rem;text-align:left}
 .flash{background:#fffae6;border:1px solid #e0c000;padding:.6rem;margin:.6rem 0}
 .secret{background:#eef;border:1px solid #99c;padding:.6rem;font-family:monospace}
 form.inline{display:inline}
 button{cursor:pointer}
</style></head><body>
<nav><strong>ampari</strong>
 <a href="/admin/buckets">Buckets</a>
 <a href="/admin/users">Users</a>
 {% if audit_enabled %}<a href="/admin/audit">Audit log</a>{% endif %}
 <form class="inline" method="post" action="/admin/logout"><button>Log out</button></form>
</nav><hr>
{% if flash %}<div class="flash">{{ flash }}</div>{% endif %}
{% block body %}{% endblock %}
</body></html>"""

_LOGIN = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>ampari admin login</title></head><body style="font-family:system-ui;margin:4rem auto;max-width:20rem">
<h1>ampari admin</h1>
{% if error %}<p style="color:#b00">{{ error }}</p>{% endif %}
<form method="post" action="/admin/login">
 <p><label>Username<br><input name="username" autofocus></label></p>
 <p><label>Password<br><input name="password" type="password"></label></p>
 <p><button type="submit">Log in</button></p>
</form></body></html>"""

_BUCKETS = """{% extends "layout" %}{% block body %}
<h1>Buckets</h1>
<form method="post" action="/admin/buckets/create">
 <input name="name" placeholder="bucket-name" required>
 <button type="submit">Create</button>
</form>
<table><tr><th>Name</th><th>Objects</th><th>Size (bytes)</th><th>Access logging</th><th></th></tr>
{% for b in buckets %}
<tr><td>{{ b.name }}</td><td>{{ b.count }}</td><td>{{ b.size }}</td>
<td>
 <form class="inline" method="post" action="/admin/buckets/{{ b.name }}/logging">
  <button type="submit">{{ "On (disable)" if b.access_logging else "Off (enable)" }}</button>
 </form>
</td>
<td><form class="inline" method="post" action="/admin/buckets/{{ b.name }}/delete">
 <button type="submit">Delete</button></form></td></tr>
{% endfor %}
</table>{% endblock %}"""

_USERS = """{% extends "layout" %}{% block body %}
<h1>Users</h1>
<form method="post" action="/admin/users/create">
 <input name="grants" placeholder="bucket1,bucket2 (optional)">
 <button type="submit">Create user</button>
</form>
{% if new_secret %}
<div class="secret"><p><strong>New user created.</strong> Copy the secret now — it will not be shown again.</p>
<p>Access key id: <code>{{ new_key }}</code></p>
<p>Secret access key: <code>{{ new_secret }}</code></p></div>
{% endif %}
<table><tr><th>Access key id</th><th>Grants</th><th></th></tr>
{% for u in users %}
<tr><td><a href="/admin/users/{{ u.id }}">{{ u.access_key_id }}</a></td>
<td>{{ u.grant_names|join(", ") }}</td>
<td><form class="inline" method="post" action="/admin/users/{{ u.id }}/delete">
 <button type="submit">Delete</button></form></td></tr>
{% endfor %}
</table>{% endblock %}"""

_USER_DETAIL = """{% extends "layout" %}{% block body %}
<h1>User {{ user.access_key_id }}</h1>
<p>Secret access key: <em>not retrievable after creation</em></p>
<h2>Bucket grants</h2>
<ul>{% for g in grants %}<li>{{ g }}
 <form class="inline" method="post" action="/admin/users/{{ user.id }}/revoke">
  <input type="hidden" name="bucket" value="{{ g }}"><button>Revoke</button></form></li>{% endfor %}</ul>
<form method="post" action="/admin/users/{{ user.id }}/grant">
 <input name="bucket" placeholder="bucket-name" required><button type="submit">Grant</button>
</form>{% endblock %}"""

_AUDIT = """{% extends "layout" %}{% block body %}
<h1>Audit log</h1>
<form method="get" action="/admin/audit">
 <input name="bucket" value="{{ bucket_filter or '' }}" placeholder="filter by bucket">
 <button type="submit">Filter</button></form>
<table><tr><th>Time</th><th>Kind</th><th>Actor / Key</th><th>Action / Op</th><th>Target / Object</th><th>Bucket</th><th>Status</th></tr>
{% for e in entries %}
<tr><td>{{ e.ts }}</td><td>{{ e.kind }}</td><td>{{ e.actor or e.access_key_id or "" }}</td>
<td>{{ e.action or e.operation or "" }}</td><td>{{ e.target or e.object_key or "" }}</td>
<td>{{ e.bucket or "" }}</td><td>{{ e.status if e.status is not none else "" }}</td></tr>
{% endfor %}
</table>{% endblock %}"""


_env = Environment(
    loader=DictLoader(
        {
            "layout": _LAYOUT,
            "login": _LOGIN,
            "buckets": _BUCKETS,
            "users": _USERS,
            "user_detail": _USER_DETAIL,
            "audit": _AUDIT,
        }
    ),
    autoescape=select_autoescape(default=True, default_for_string=True),
)


def render(name: str, **context) -> str:
    return _env.get_template(name).render(**context)

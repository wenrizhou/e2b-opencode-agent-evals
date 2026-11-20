# Standalone Leaderboard Viewer

`leaderboard_server.py` serves a single exported HTML report. It does not load
trajectories, rubrics or annotations and does not require `server.py` to run.
It uses only the Python standard library.

From the `trajectory_viewer` directory, start the seven-model report:

```bash
python3 leaderboard_server.py \
  --html ../arena/out/direct7_first300_20260928/leaderboard/leaderboard.html \
  --host 0.0.0.0 \
  --port 37002
```

On the server, open `http://127.0.0.1:37002/`. Outside the cluster, use the
platform's public hostname/IP and exposed port. That port must map to this node
and the internal port passed to `--port`; internal and external ports need not
be identical. Two services cannot bind the same address and port. If the
trajectory viewer already occupies this port, choose another port and map it.

`--html` is required. Defaults: `--host 127.0.0.1`, `--port 8766`.
The only routes are `/`, `/index.html`, and `/leaderboard.html`. Neighboring
battles, JSON, credentials and directories are not served. The selected HTML's
contents, including its embedded metadata, are visible to visitors.

Optionally add `--report-html PATH/report.html` to serve an analysis report at
`/report.html` on the same port. The root and leaderboard aliases continue to
serve `--html`. Only these explicitly selected HTML files are exposed; their
neighboring report JSON, caches and credentials remain inaccessible.

When the cluster exposes only the leaderboard port, add `--viewer-port 37006`
to forward `/trajectories/` to a trajectory viewer already running on
`127.0.0.1:37006`. The root still serves the selected leaderboard HTML.
For example, the public viewer URL becomes
`https://cybertron.modelbest.co/beijing/job/ID/expose/trajectories/`.
The proxy forwards viewer pages, assets, API requests and review submissions;
platform cookies and authorization headers are not sent to the viewer.

The leaderboard header links to `report.html`, and the report navigation links
back to `index.html`. Serve both pages with `--report-html` to use these links.
Relative links preserve an external proxy prefix such as `/beijing/job/ID/expose/`
and discard trajectory query parameters when changing pages.

Re-export to the same HTML path, then refresh the browser to see the update;
the server rereads the file on every request. Restart with a different `--html`
argument to switch reports. Stop a foreground server with Ctrl+C.

To keep running after terminal disconnection, prefix the command with `nohup`
and append `> /tmp/agent-leaderboard.log 2>&1 &`. This does not configure automatic
startup after a machine reboot. Existing trajectory viewer commands are unchanged.

This service does not generate reports or alter evaluation conditions or scores.
Generate reports using `arena/export_html.py` (see `arena/HTML_REPORT.md`).

From the repository root, verify with:

```bash
python3 -m unittest discover -s trajectory_viewer/tests -v
```


The first-300s report includes model diagnostics (137 tasks/model after excluding
050) and a separate 600-second recovery card. Build it with
`arena/build_diagnostics.py --spec arena/diagnostics_direct7.json --out NEW_DIRECTORY`
using the Arena Python environment. See `arena/HTML_REPORT.md` for the exact
selection, ranking, missing-data and battle-reuse rules. The old seven-model
battle files remain unchanged.

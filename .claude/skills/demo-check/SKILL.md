---
name: demo-check
description: See a UI change working in the local demo (no Google) at phone size in the built-in browser — start the demo in a scratch folder, log in, drive the page, stop it. Use after changing templates, app.js or app.css, or when the user asks to show or check a screen.
---

# Check a change in the local demo

## Start

The repo's `data-demo/` holds an old seed with real surnames — never use it, never commit it, don't screenshot
it. Run the demo from an empty scratch folder instead (the demo keeps its data in `./data-demo` of the current
directory and regenerates fictional lessons on every start):

```bash
mkdir -p <scratchpad>/demo && cd <scratchpad>/demo && exec <repo>/.venv/bin/tutorledger demo --port 8002
```
Run it in the background, wait until `curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/login` gives
200, then open `http://localhost:8002/demo/login` (teacher; `?who=admin` for the admin) with `preview_start`.
The venv is an editable install, so the demo runs the working tree.

## Drive

- Teachers use phones: `resize_window` preset `mobile` (375×812); reset to `desktop` when done.
- Focus-dependent UI (pickers, keyboard handlers): programmatic `.focus()` does not fire focus events while the
  pane is not focused — tap with `computer left_click` instead.
- To exercise "server down" handling without stopping the server, override `window.fetch` in the page to
  return `new Response("", {status: 502})`, then restore it.
- The update banner: write a line to `<scratchpad>/demo/data-demo/notice.txt`; delete it after.
- `An unknown error occurred when fetching the script` in the console is the service worker: the pane cannot
  register one. Verify service-worker behaviour in real Safari/Chrome and say so in the report.

## Finish

Stop the background demo task (TaskStop). Report what was checked in the demo and what can only be checked on
a real phone. Bump `?v=` of app.css/app.js in `base.html` and `sw.js` (and `VERSION` in `sw.js`) when they
changed, or phones keep the old files.

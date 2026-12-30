# Dashboard

The dashboard is an optional, read-only web view of runs held by a
coordinator. It shows the verdict and policy flags, why each component was
affected, coverage gaps, a timeline of queue waits and attempts, and the
evidence for each task. It displays stored results and never decides a
verdict.

## Run it

The coordinator must be running with PostgreSQL. Then:

```sh
cd dashboard
npm ci
npm run build
CHANGESAFETY_API_TOKEN=... CHANGESAFETY_COORDINATOR=http://127.0.0.1:8765 npm start
```

Open http://127.0.0.1:3000. For a complete demo with throwaway data:

```sh
cd dashboard && npm ci && npm run build && cd ..
python examples/dashboard_demo.py
```

Node.js 20.9 or newer is required. `npm run dev` starts a development server.
`CHANGESAFETY_TIMEOUT_SECONDS` changes how long the dashboard waits for the
coordinator (default 15).

## How it is protected

- The browser talks only to the dashboard server. The server adds the API
  token, so the token never reaches the browser.
- The token travels over plain HTTP only to localhost. Any other coordinator
  address must use HTTPS. Redirects are not followed.
- The dashboard sends only GET requests. There are no buttons that change a
  run.
- Both servers listen on localhost only. The dashboard has no login of its
  own, so anyone who can open its port can read every run. Do not expose it
  to a network.
- Pages cannot be framed, and artifacts are always downloaded, never
  displayed.
- Text from the repository is rendered as text.

## Reading a run

- The policy result appears only after the run finishes. Reload the page to
  see newer results.
- `INFO` flags, such as a failed optional check, do not affect the verdict.
- A canceled run is labeled Canceled. Its verdict is INCONCLUSIVE.
- Arrows point from the change to what it affects. **Show details** lists the
  full paths, line numbers, and import statements.

## Limitations

- One coordinator per dashboard.
- The run list shows the newest 100 runs.
- Local runs stored without a coordinator are not shown. Use
  `changesafety report` or `changesafety summary` for those.

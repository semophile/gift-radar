# Mini App presentation

This directory contains the independently deployable UI. Radar workers never import it.

Local build: `npm run build`.
From the repository root run `.venv\Scripts\python.exe -m uvicorn presentation.server:app --host 127.0.0.1 --port 8010 --no-access-log`.
Open http://127.0.0.1:8010 . Development: `npm run dev` proxies `/ui` to this local preview.

No tgcloud handlers are active. The scaffold echo handler is kept under examples/ only.
Do not push this project onto the production bot until webhook ownership and authenticated
public read-only API hosting are arranged. No login, push, migrate or Bot API operations
were performed. Serverless credentials are neither needed for local preview nor embedded
in the build. A serverless app token is not a Radar read API credential.

The presentation API is loopback-only and explicitly rejects remote clients and unknown
Host headers. It is not a public API deployment. Cloud hosting requires an authenticated
read-only bridge; never expose the current DB-backed preview directly to the internet.

Candidate links use `#candidate/<id>`. Main Mini App start parameter `candidate_<id>`
resolves to the same route. No bot alerts or menu buttons are changed by this UI.

# Message Found

Start with README.md and docs/DEVELOPMENT.md. Read DESIGN_BASELINE.md and the UI
protection file in artifacts/live_validation before editing a UI file. The current
design and prompt contracts are frozen. Ask the owner for specific approval before
changing the UI and compare rendered screens at the documented viewports afterward.

Use fresh local state and fake transports for development. Do not call paid
providers, COUNT endpoints, or deploy unless the owner starts that work. Keep real
credentials, private research data and live accounting state outside Git.

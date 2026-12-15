# TODO

- [ ] Tell suspended hosts apart from shut-off hosts.
  - Reporter: on systemd `PrepareForSleep` / `PrepareForShutdown` (delay inhibitor lock),
    send one last report with `state: "suspending"` or `"shutting_down"`.
  - Server: keep that state in `/api/hosts`; show "Suspended" / "Shut down" instead of "Offline".
    A silent host with no final state stays "Offline" (crash or power loss).
  - UI: update the pill in `index.html` and `bridge.html`.
  - Optional: Wake-on-LAN button for suspended hosts.

# .github/workflows/: automatic checks on GitHub

`tests.yml` runs the whole test suite on GitHub's servers on every push and pull
request, every Monday, and by hand (`workflow_dispatch`). It runs twice:

- **pinned:** with the pygpod version the docks install (`pi/requirements.txt`);
- **latest:** with the newest pygpod release, so a pygpod update that would break
  the dock shows up here before any dock gets it.

Both go through `scripts/test_pygpod.sh`, so the iPod tests run too. To run the same
check locally: `scripts/test_pygpod.sh` or `scripts/test_pygpod.sh latest`.

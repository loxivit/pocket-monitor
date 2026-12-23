# Contributing

**Found a bug?** Open an issue and fill in the form. The log helps most.

**Want to change something?** For anything big, open an issue first so we can agree on it. Then:
1. Read [ARCHITECTURE.md](docs/ARCHITECTURE.md), and [DECISIONS.md](docs/DECISIONS.md) for anything that looks odd: it may be odd on purpose.
2. Run `python tests/run_tests.py` (about 90 seconds). It uses a pretend 3DS, so you don't need a console.
   Add a test for each bug you fix.
3. In the pull request, say what you tested on a real 3DS and what you didn't, and whether AI helped.

**Please keep these:**
- The PC app and the 3DS app are a pair. A changed message must be changed in `host/host.py`, `client/source/main.c`,
  `host/fake_client.py` and `PROTOCOL.md`. Add new message types instead of changing old ones.
- Never send HELLO before login is finished, and never weaken pairing: it's what guards the PC.
- Don't turn the HOME button back on. It froze a real console.
- Don't rename the settings folder, the scheduled tasks or `sdmc:/3ds/3dsmonitor/`. People would lose their pairing.

**Security problem?** Don't post the details in an issue. Use **Report a vulnerability** on the repository's Security tab.

Contributions are published under the project's license, GPL-3.0.

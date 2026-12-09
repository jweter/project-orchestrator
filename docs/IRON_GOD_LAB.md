# Iron God Lab: Windows qualification environment

## No-extra-storage path (preferred on Azathoth)

Use the existing public-repository Windows CI VMs for full collection,
and a small local fixture replay for fast debugging. Neither requires
a dedicated guest disk. The ordinary CI workflow and required status
contexts are unchanged; no new runner, schedule or paid service.

In a clean disposable checkout with the existing development dependencies:

    python scripts/iron_god_lab_replay.py --scratch-parent C:/IronGod/TestTemp

The replay uses separate scratch profile, temp, Git configuration and
Ollama lock paths, an allowlisted environment, local-only Git protocol,
and selected existing deterministic test fixtures. It retains JUnit and
a receipt outside the checkout. It is not a security sandbox: use only
reviewed source and fixtures, never untrusted generated code. It does
not launch production, perform actual inference or replace full preflight.
No skipped tests or missing receipts count as a pass. Existing Windows CI
proves fresh-VM integration, not Windows 11 guest installation, live
Ollama, host power loss, or actual autonomous delivery.

## Exact-candidate minimum viable engine (MVE) replay

Run the dedicated ten-case MVE profile from a clean disposable checkout:

    python scripts/iron_god_lab_replay.py --scratch-parent C:/IronGod/TestTemp --profile mve --expected-revision <40-char-commit>

It refuses a different candidate revision before creating scratch state.
The selected scenarios exercise the existing product lane with fake workers
and GitHub, including exact target selection, successful simulated merge,
failed preflight, no retries or fallback, changed base, invalid or missing
target, historical attempts, and harvest of existing planning and Godot
jobs. Exactly ten tests with zero failures, errors or skips are required.
The receipt records the profile, selectors, expected and observed revision,
expected case count and observed JUnit totals. This is simulated delivery
qualification only; it grants no permission to change a live engine or
claim real autonomous delivery. No additional storage device is required.

## Controlled fault-injection replay

    python scripts/iron_god_lab_replay.py --scratch-parent C:/IronGod/TestTemp --profile faults --expected-revision <40-char-commit>

The fault profile runs exactly 13 cases using 11 existing product-lane
fixtures. It exercises uncertain spawn acknowledgement and supervisor
restart, missing active records, unverifiable process identity, failed
CI, exhausted repair, rejected preflight, malformed model replies,
failed merge, revoked authority, unavailable CI observations and fixed
publication deadlines. Assertions check fail-closed behavior, no duplicate
launches, preserved ownership and backlog state, and no unsafe publication.
Recovery of CI observation is simulated, not an actual service recovery.
It is not a real process kill, host power loss, or live model/GitHub test.
Use the same exact-SHA, isolated environment, evidence and disk admission
requirements as the MVE profile.

## Combined exact-candidate fixture qualification

    python scripts/iron_god_lab_replay.py --scratch-parent C:/IronGod/TestTemp --profile qualification --expected-revision <40-char-commit> --expected-regression-count 58

Use the reviewed regression count for the candidate (58 on the current
lab baseline; update the explicit count when reviewed test coverage changes).
Run regression, MVE and fault profiles serially, each in separate scratch.
A stage must have its expected selectors, exact revision and exact case
count with no failure, error or skip. A refused or failed stage stops
the sequence; subsequent profiles are not claimed as passed.
The combined receipt is qualification.json alongside the first profile's
receipt. Individual JUnit reports remain available in each profile's
scratch. Counts across profiles may overlap and are executions, not
unique tests. This is still fixture qualification only, not real
autonomous delivery, full native preflight, or a security sandbox.

## Optional persistent VM

Lab 0.1 uses the existing engine and tests, not a competing scheduler.
Requires VirtualBox 7.2, verified official Windows 11 ISO and a
destination with 120 GiB free (100 GiB dynamic disk plus reserve).
External SSD recommended. Verify compatibility with the active Windows
hypervisor. Never disable host security or reboot unattended.

Host commands, from an authorized clean checkout:

    python scripts/iron_god_lab.py plan --folder E:/Lab --iso E:/Windows11.iso
    python scripts/iron_god_lab.py create --folder E:/Lab --iso E:/Windows11.iso --iso-sha256 <official-sha256> --vbox "C:/Program Files/Oracle/VirtualBox/VBoxManage.exe"

Plan is read-only. Create provisions a powered-off VM, refuses existing names
and paths, and does not automatically delete partial creations. Inspect all
isolation settings before boot, including secure boot, network, clipboard,
USB and shared folders. Install Windows using licensed or evaluation media
and supported setup. If connectivity is required, stop and plan restricted
setup before enabling it. Never attach production disks or profiles.

    python scripts/iron_god_lab.py export --revision <40-char-commit> --output E:/Lab/engine.zip

Review tracked archive contents for secrets before transfer. Verify digest.
Transfer source, verified offline Python 3.12 and dev wheels via read-only
media. In guest extract into fresh directory, create a guest-local venv and
install offline from wheelhouse. Run targeted engine tests then full suite
with isolated temp directory. No production install scripts, credentials,
state databases, release pins, runtime leases or scheduled tasks. Record
guest OS, source commit, dependencies and tests. Take powered-off clean
snapshot after verified installation. Monitor host free space. Never run
production and lab inference simultaneously on the 16 GB host.

Lab 0.1 is complete only after actual guest boot and isolation checks,
engine installation and tests inside guest. Host mocked provisioning tests
are not guest verification. Lab 0.2 uses deterministic tests and disposable
local Git repositories. Later phases qualify local Ollama and authorized
test repository delivery, then deliberate failures. No production credit.

The guest bootstrap is available as scripts/iron_god_lab_guest.py. Copy it
from reviewed source onto read-only media. After installing Python and Git,
prepare a reviewed hash-locked dependency file and its offline wheelhouse
(including build tools and dev requirements). Run the bootstrap inside the
offline VirtualBox guest only, with absolute paths:

    python iron_god_lab_guest.py --source D:/engine.zip --source-sha256 <archive-sha> --wheelhouse D:/wheels --requirements D:/requirements.lock --requirements-sha256 <lock-sha> --dest C:/IronGodLab

It refuses non-Windows or non-VirtualBox guests and active network adapters,
requires verified input hashes and a new destination, installs into a local
venv and runs selected smoke tests. It does not start a supervisor or
perform a full-suite or actual-delivery qualification. Guest detection is
a guardrail, not a security boundary; inspect hypervisor isolation first.


Qualification evidence checks individual JUnit case identities and outcomes
against suite totals, rejects duplicate or missing cases, and requires every
selected module or function to appear in the report. Counts alone cannot
establish a passing replay. This is fixture evidence, not live delivery.

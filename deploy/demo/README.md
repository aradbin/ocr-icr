# Demo kit: OCR/ICR on one server, without internet

Shows the whole flow: a filled form goes in, people check the fields, and the result comes out as files.

**Synthetic data only.** The sign-in uses made-up users with one shared password and no second factor, and
uploads are checked against a test pattern, not real virus signatures. Never load real customer forms, and
never use this kit for real work (ADR 0043).

## What the server needs

- x86-64 processor, 4 cores, 8 GB of memory, 10 GB of free disk space for Docker plus 2 GB for this folder.
- Ubuntu 24.04. Another Linux works if Docker Engine 27 or later with the Compose plugin is already there.
- No internet. Ports 8443 and 8444 free, and the network range 172.30.1.0/24 unused.

## From this repository to a running demo, on one machine

For a test server that has internet. It builds the bundle with automatic reading, then installs it on the same
machine. It needs Ubuntu 24.04 on an Intel or AMD processor, 8 GB of memory and 20 GB of free disk space.

**1. Install the tools**, in a root shell:

```bash
sudo -i
apt-get update
apt-get install -y git make curl docker.io docker-buildx docker-compose-v2
curl -LsSf https://astral.sh/uv/0.11.32/install.sh | sh
. "$HOME/.local/bin/env"
```

**2. Build the bundle:**

```bash
git clone https://github.com/aradbin/ocr-icr.git
cd ocr-icr
make demo-bundle DEMO_FLAGS=--reading
```

It ends with a line that starts with `bundle:`. `--reading` downloads the reading model and signs it for this
bundle. Without it, people key every field.

**3. Install it.** Use the server's own fixed address in place of `192.168.1.50`:

```bash
mkdir -p /opt/ocricr-demo
tar -C /opt/ocricr-demo --strip-components=1 -xf out/demo/ocricr-demo-*.tar
cd /opt/ocricr-demo
./demo.sh install --host 192.168.1.50
```

Leave `--host` out if you will only open the demo on the server itself. It ends with the address, the user names
and the password. Keep ports 8443 and 8444 closed to the internet.

**4. Check that reading is on:** `docker logs ocricr-demo-worker-1 2>&1 | grep model.verified` prints one line. Then
sign in as `operator1` and open Check: text fields arrive filled in, under "The computer read".

To move to a newer version: `./demo.sh wipe`, delete `/opt/ocricr-demo` and the old file in `out/demo`, run
`git pull`, and repeat steps 2 and 3.

## Install a finished bundle, without internet

Copy the `.tar` file to the server, for example with a USB stick. Then:

```bash
sha256sum ocricr-demo-*.tar                  # compare with the .sha256 file made at the build
sudo mkdir -p /opt/ocricr-demo
sudo tar -C /opt/ocricr-demo --strip-components=1 -xf ocricr-demo-*.tar
cd /opt/ocricr-demo
sudo ./demo.sh install --install-docker      # leave the option out if Docker is already installed
```

It ends with the address, the user names and the password. `sudo ./demo.sh status` shows them again.

**Showing it from other computers:** by default only the server itself can open the demo. To open it to the
network, install with the server's fixed address or name: `sudo ./demo.sh install --host 192.168.1.50`. A name
must be known to the network's DNS. To change it later, wipe and install again.

**Browser warning:** the certificate is made during the install, so browsers warn about it. Import `ca.crt` from
the folder as a trusted authority, or accept the warning once for port 8443 and once for port 8444.

## Show it

Sign in as `demo1`. This one account uploads forms, checks them, handles stopped ones and downloads the results.
Every value is checked once.

**To show the check by a second person**, which is how a bank would work, run `sudo ./demo.sh people two`. It
counts for forms uploaded from then on; `people one` goes back. Everyone has the same password. Use a separate
browser profile or private window for each person.

| Step | Sign in as |
|---|---|
| Upload a form from `samples/live` | `operator1` |
| Key the fields | `operator1` |
| Key the critical fields a second time, without seeing the first value | `operator2` |
| Decide where the two differ | `senior1` |
| Follow the work, see refused files and pages | `supervisor1` |

The Configuration and Audit pages (`config1`, `config2`, `sysadmin1`, `auditor1`) are not built yet and say so.

Then `sudo ./demo.sh results` copies the finished forms, as JSON and as a CSV that opens in Excel, to `results/`.
Six sample forms are already waiting after an install. `samples/blank-form.pdf` is the empty form.

## Daily use

| Command | What it does |
|---|---|
| `sudo ./demo.sh stop`, `start` | Stops and starts; keeps all data. After a server restart it comes back by itself. |
| `sudo ./demo.sh people one`, `two` | Who checks a form: one account does everything (as installed), or the important fields need a second person. Keeps all data. |
| `sudo ./demo.sh add-form FILE` | Adds another form, so that its scans are recognised. Keeps all data. Its CSV results go to a folder of their own. |
| `sudo ./demo.sh reset` | Deletes every form and result, also added forms, and loads the samples again. The password and certificate stay. |
| `sudo ./demo.sh wipe` | Deletes the demo, its data, its keys and its images. This folder and Docker stay. |

`reset` and `wipe` ask first; `--yes` skips the question. Run `wipe` after a demo on someone else's server, then
delete the folder.

**Adding a form:** set it up with `docs/form-setup-guide.md`, copy the file that `formdef bundle` made to the
server, and run `add-form` with it. Print the blank form, fill it in with invented details, scan it in greyscale or
colour at 300 DPI, and upload it. A bank's form never goes into the repository or the bundle.

## If something goes wrong

- **The install stopped halfway:** run the same command again. It continues, starting the data afresh.
- **It does not start:** `docker logs ocricr-demo-api-1`, or `-worker-1`, `-keycloak-1`, `-postgres-1`.
- **Sign-in fails from another computer:** the address in the browser must be exactly the one given to `--host`.
- **The certificate lapsed:** it lasts 397 days. Wipe and install again.

## Building the bundle

On a machine with internet and this repository: `make demo-bundle`. The file is written to `out/demo/`.

`make demo-bundle DEMO_FLAGS=--reading` adds automatic reading: it downloads the pinned model (ADR 0045) and signs
it with a key made for that bundle, whose private half is deleted. To use a model you signed yourself:
`make demo-bundle DEMO_FLAGS="--models DIR --model ID@VERSION --model-key PUBLIC.pem"`. The worker checks the
signature before it opens a model. Without models, people key every field.

`deploy/demo/test.sh out/demo/ocricr-demo-*.tar` tests a bundle on a clean machine without a network; with
`--browser` it runs the whole flow in a browser.

**Not there yet:** the bundle is not signed, because there is no release key yet (ADR 0010). The checksums find a
damaged copy, not a deliberate change, so carry the file yourself and compare the `.sha256`.

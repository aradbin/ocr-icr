# 0022. Intake limits and decoder isolation

- **Status:** Accepted (the container settings are applied with the Compose stack, Phase 1 step 18)
- **Date:** 2026-11-26
- **Deciders:** human (Phase 1 plan approval, §5.4, including the limit defaults); agent
- **Related:** BUILD_PLAN §5.2 (untrusted input); threat model T01–T04; ADRs 0014, 0019, 0023

## Context

Scanned files are attacker-controlled bytes, and image and PDF parsers are the platform's largest
attack surface (threat model §5, item 4). Three threats apply:
- a hostile file can exhaust memory or disk (T01);
- it can exploit a parser bug (T02);
- it can carry active content (T03).

The bytes must also be identified by content, never by name (T04).

## Options

| Option | How | Verdict |
|---|---|---|
| **A. Separate decoder container, plus a fresh limited child process per file** | Container: no network, no credentials, read-only root, non-root, all capabilities dropped, memory and PID limits. Workers talk to it over a Unix socket on a shared volume. Inside, every file goes to a new process that limits itself | **Chosen** (plan §5.4 recommendation) |
| B. Subprocess sandbox inside the worker | rlimits plus Landlock or seccomp | Landlock network rules need Linux ≥ 6.7, which RHEL 9-class bank kernels (5.14) lack. Python seccomp bindings are LGPL. And the worker's database and storage credentials would sit in the same container as the parser |
| C. Decode in the worker process | — | Rejected: a parser exploit would get the worker's credentials |

## Decision

**Identification:** the type comes from magic bytes only (`detect_kind`). Only PNG, JPEG, TIFF and PDF
are accepted; a PDF header must sit at byte 0. Pillow is told to use **only** the parser of the
sniffed type (`Image.open(formats=[...])`), so a file can't reach a different parser by lying.

**Limits checked before pixels are decoded** (plan §5.4 defaults; tenants may lower them, never above
the hard caps; the decoder service re-checks the caps, so a compromised worker can't ask for more):

| Limit | Default | Hard cap | Where it is enforced |
|---|---|---|---|
| File size | 100 MB | 500 MB | Before sending; again in the child |
| Pages per file | 200 | 1,000 | From the TIFF directory count or the PDF page count, before decoding |
| Pixels per page | 80 MP | 150 MP | From the image header, or the PDF page size at render resolution, before decoding; Pillow's own bomb check stays as a backstop at the hard cap |
| Time per page | 20 s | 60 s | Wall clock in the parent; the child is killed with its whole process group. Also a CPU-time rlimit in the child |
| Memory | 1.5 GB | 4 GB | `RLIMIT_AS` in the child |

**The decoder process** (`python -I -m ocricr.ingestion.decoder_child`):
- starts with an empty environment and isolated Python, in its own session, with only stdin and
  stdout;
- imports its libraries, reads the request, then sets these limits on itself before reading the
  file: no core dumps, no file writes (`RLIMIT_FSIZE` 0), at most 16 file descriptors, memory and CPU;
- decodes, and writes pages as fresh 8-bit PNGs (grayscale or RGB, transparency flattened onto
  white, 16-bit scaled to 8-bit), with the scan's bit depth and DPI as metadata;
- exits after one file.

Everything else in the original file is dropped by the re-encoding: container, metadata and trailing
bytes. Library warnings are ignored, because their text quotes file content.

**The decoder service** (`python -m ocricr.ingestion.decoder_service <socket>`):
- a threaded Unix-socket server with a bounded number of concurrent children (default 2);
- the socket is mode `0660`, shared with the workers through a group;
- the protocol is framed: request `R` (kind and limits), then `D` (bytes); response per page `M`
  (metadata) then `I` (PNG), then `E` (page count or reason);
- every failure is a code-defined reason; library error text never crosses the socket.

Workers use `SocketDecoder`. An unreachable service gives `decoder_unavailable` (retryable); all other
reasons are permanent.

**Reasons:**
- `file_too_large`, `too_many_pages`, `image_too_large`;
- `decode_failed`, `decode_timeout`, `decoder_memory_exceeded`;
- `image_mode_unsupported`;
- `pdf_encrypted`, `pdf_empty`, `pdf_form_answers` (ADR 0023);
- `decoder_protocol_error`, `decoder_unavailable`.

**Fuzzing:**
- **atheris** (Apache-2.0, dev only) drives the in-process `decode` with coverage guidance
  (`tools/fuzz/fuzz_decoder.py`).
- It runs in CI as bounded sessions: `scripts/fuzz-decoder.sh`, 18 × 10,000 inputs, with a time
  limit per input, a memory limit per session and a 1 GB limit on any single allocation. Any crash, hang or unexpected exception fails the job and uploads the
  reproducer.

## Evidence (tests in CI)

- **Formats:** grey, RGB, RGBA, palette, bitonal and 16-bit PNG; RGB, CMYK and grey JPEG;
  multi-page TIFF; scanner PDFs (JPEG and CCITT); a PDF built from strips; a PDF without images.
  Lossless inputs keep their exact pixels.
- **Hostile corpus**, generated at test time with no binary fixtures; each ends as pages or a reason:
  - lying dimensions in PNG, JPEG and TIFF headers (10 gigapixels declared);
  - a real 81 MP zlib bomb that compresses to a few hundred kB;
  - a TIFF with 201 pages;
  - truncated files and garbage after valid magic bytes;
  - a PDF+ZIP polyglot and a PNG with trailing HTML;
  - PDFs with JavaScript (OpenAction and document-level), Launch actions, URI links and external
    references, with and without passwords;
  - 50,000-level nesting, a 201-page flood, and a 200 × 200 inch page.
- **Nothing is followed:** a local HTTP listener receives no request from URI or JavaScript PDFs, a
  Launch action creates no file, and no payload marker survives in the output.
- **Process control:** a 200 MB memory limit turns an 8,000 × 8,000 colour page into a reason, not a
  crash. A per-page timeout kills the child, and no child process is left behind.
- **Service:** round trip; limits above the hard caps are refused; garbage input gets a reason; an
  absent socket gives `decoder_unavailable`; the socket is group-only.
- **Speed:** an A4 page at 300 DPI decodes in about 0.35 s including the child process start (cloud
  container, indicative only).
- **Fuzzing:** 160,000 inputs locally found no crash, hang or unexpected exception.
  - **One finding.** The first long runs hit atheris' memory limit after about 40,000 inputs. Python's
    warning registry kept every distinct Pillow warning text ("expecting 12 bytes but only got 8"),
    so it grew without bound on mutated files. The decoder now ignores library warnings.
  - **The rest is atheris' own bookkeeping**, about 40 KB per input. 30,000 mutated decodes without
    atheris stay flat at 56 MB. Hence the bounded sessions.
  - **On CI**, the fourth of six 30,000-input sessions crossed 3 GB once the shared corpus held more
    PDFs. The input libFuzzer saved used 96 MB on its own. Sessions were shortened to 10,000 inputs,
    keeping the total, and a single-allocation limit keeps catching genuine oversized allocations.

## Consequences

- One more service in the stack: the decoder container (step 18), with a shared socket volume.
- Decoding costs a process start per file (about 0.3 s). That is acceptable within the 30 s per-AOF
  budget. A pool of pre-started children is possible later behind the same interface.
- Pages leave the decoder at most at the size limits above, so later stages can trust page
  dimensions.
- The intake job handlers that call the decoder, and the upload records, come in step 5b.

## Addendum (2026-11-26): intake records and jobs (Phase 1 step 5b)

**Flow:**
1. `Intake.receive` streams the original into `EncryptedObjectStore` (write-once, opaque content type)
   while counting bytes. A file over the size limit is rejected **during** the stream: nothing is
   stored, and the upload is recorded as `rejected` with `file_too_large`.
2. Otherwise the upload is recorded as `received`, and `intake.safety` is enqueued in the same
   transaction.
3. **`intake.safety`** reads the first 1 KiB, decides the type by content and checks the size. It
   either rejects (`file_type_unsupported`, `file_too_large`) or accepts the file and enqueues
   `intake.decode`.
4. **`intake.decode`** sends the original to the decoder (`SocketDecoder` in production,
   `SandboxDecoder` only in development and tests: the worker refuses `local` in production). Each
   page is stored encrypted at `uploads/<upload>/pages/<nnnn>.png`. Then, in one transaction:
   - the pages are registered in `pipeline_pages`;
   - each gets a `pipeline.qa` job;
   - the upload becomes `decoded` with its page count.

   Decoder rejections become `rejected` with the reason. `decoder_unavailable` is retried; when it
   finally dead-letters, the upload becomes `failed`.

**Upload states:** `received → accepted → decoded`. They end as `rejected` (a property of the file,
with a reason) or `failed` (the system gave up, with the job's reason). Supervisors' exception queue
(step 16) lists both.

**Idempotency:**
- Each step acts only from its expected state.
- Pages are registered once per `(upload, position)`.
- Page objects written by an earlier attempt are reused.
- QA jobs have stable idempotency keys.

A test repeats a decode after a simulated crash and finds no duplicate pages or jobs.

**Privacy:** original file names often name the customer. They are sealed with `ValueCipher` (bound
to the upload row) and never logged. A test with a customer-like file name checks the logs and the
stored column.

**Known gap:** objects can be left without a record in two cases: when the database write after
storing an original fails, and for the pages of a file that is rejected part-way through decoding.
They are encrypted and unreachable; the retention purge (Phase 3) removes unreferenced objects.

## Addendum: malware scan in the safety check (step 20c, 2026-11-29)

After the type and size checks, and before the decode job is queued, the safety check now streams
every upload to ClamAV in its own container (ADR 0041). Three new reasons:

- `malware_found`: refused;
- `malware_scan_failed`: refused, because the file could not be scanned completely;
- `malware_scanner_unavailable`: retried, then failed.

An upload is never accepted, and never decoded, unscanned.

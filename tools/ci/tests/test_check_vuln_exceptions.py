import datetime as dt
from pathlib import Path

from check_vuln_exceptions import IGNORE_FILES, main, osv_problems, problems

TODAY = dt.date(2026, 11, 29)
REASON = "gosu never runs here: the stack starts PostgreSQL as its own user"


def _file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "trivyignore.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def _entry(vid: str = "CVE-2025-68121", expiry: str = "2027-02-01", **extra: str) -> str:
    lines = [f"  - id: {vid}", f"    statement: '{REASON}'", f"    expired_at: {expiry}"]
    lines += [f"    {k}: {v}" for k, v in extra.items()]
    return "\n".join(lines)


def test_a_reasoned_scoped_exception_with_an_expiry_passes(tmp_path: Path) -> None:
    body = "vulnerabilities:\n" + _entry(paths="[usr/local/bin/gosu]") + "\n"
    assert problems(_file(tmp_path, body), TODAY) == []


def test_an_empty_file_passes(tmp_path: Path) -> None:
    assert problems(_file(tmp_path, "vulnerabilities: []\n"), TODAY) == []


def test_an_exception_needs_a_reason(tmp_path: Path) -> None:
    body = (
        "vulnerabilities:\n  - id: CVE-2025-68121\n    expired_at: 2027-01-01\n    statement: ok\n"
    )
    assert any("statement" in p for p in problems(_file(tmp_path, body), TODAY))


def test_an_exception_needs_an_expiry_within_93_days(tmp_path: Path) -> None:
    never = "vulnerabilities:\n  - id: CVE-2025-68121\n    statement: '" + REASON + "'\n"
    assert any("expired_at" in p for p in problems(_file(tmp_path, never), TODAY))
    late = "vulnerabilities:\n" + _entry(expiry="2027-03-03") + "\n"
    assert any("more than 93 days" in p for p in problems(_file(tmp_path, late), TODAY))
    edge = "vulnerabilities:\n" + _entry(expiry="2027-03-02") + "\n"
    assert problems(_file(tmp_path, edge), TODAY) == []


def test_an_expired_exception_fails_until_it_is_removed_or_decided_again(tmp_path: Path) -> None:
    body = "vulnerabilities:\n" + _entry(expiry="2026-11-29") + "\n"
    assert any("expired on 2026-11-29" in p for p in problems(_file(tmp_path, body), TODAY))


def test_ids_are_checked_and_not_listed_twice(tmp_path: Path) -> None:
    bad = "vulnerabilities:\n" + _entry(vid="all") + "\n"
    assert any("CVE or GHSA" in p for p in problems(_file(tmp_path, bad), TODAY))
    twice = "vulnerabilities:\n" + _entry() + "\n" + _entry() + "\n"
    assert any("listed twice" in p for p in problems(_file(tmp_path, twice), TODAY))


def test_secret_exceptions_follow_the_same_rules_and_name_their_files(tmp_path: Path) -> None:
    scoped = "secrets:\n" + _entry(vid="private-key", paths="[etc/ssl/private/x.key]") + "\n"
    assert problems(_file(tmp_path, scoped), TODAY) == []
    anywhere = "secrets:\n" + _entry(vid="private-key") + "\n"
    assert any("name its paths" in p for p in problems(_file(tmp_path, anywhere), TODAY))
    late = "secrets:\n" + _entry(vid="private-key", expiry="2028-01-01", paths="[a]") + "\n"
    assert any("more than 93 days" in p for p in problems(_file(tmp_path, late), TODAY))


def test_scopes_must_be_lists_of_strings(tmp_path: Path) -> None:
    body = "vulnerabilities:\n" + _entry(purls="pkg:deb/debian/zstd") + "\n"
    assert any("purls must be a list" in p for p in problems(_file(tmp_path, body), TODAY))


def test_only_vulnerability_and_secret_exceptions_are_allowed(tmp_path: Path) -> None:
    body = "vulnerabilities: []\nmisconfigurations:\n  - id: DS002\n"
    assert any("misconfigurations" in p for p in problems(_file(tmp_path, body), TODAY))


def test_unreadable_files_fail(tmp_path: Path) -> None:
    assert problems(tmp_path / "missing.yaml", TODAY)
    assert problems(_file(tmp_path, "vulnerabilities: [unclosed\n"), TODAY)
    assert problems(_file(tmp_path, "- just a list\n"), TODAY)


def test_the_repository_exceptions_follow_the_rules() -> None:
    assert main(IGNORE_FILES) == 0


def _osv(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "osv-scanner.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_osv_exceptions_follow_the_same_rules(tmp_path: Path) -> None:
    head = f'[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "{REASON}"\n'
    assert osv_problems(_osv(tmp_path, head + "effectiveUntil = 2027-01-21\n"), TODAY) == []
    for body, expected in (
        (head, "expired_at"),
        (head + "effectiveUntil = 2026-11-29\n", "expired on 2026-11-29"),
        (head + "effectiveUntil = 2027-03-03\n", "more than 93 days"),
        (head.replace(REASON, "ok") + "effectiveUntil = 2027-01-21\n", "statement"),
        ('[[PackageOverrides]]\nname = "pillow"\nignore = true\n', "PackageOverrides"),
        ("IgnoredVulns = [unclosed", "cannot read"),
    ):
        assert any(expected in p for p in osv_problems(_osv(tmp_path, body), TODAY))


def test_a_missing_osv_file_means_no_exceptions(tmp_path: Path) -> None:
    assert osv_problems(tmp_path / "osv-scanner.toml", TODAY) == []

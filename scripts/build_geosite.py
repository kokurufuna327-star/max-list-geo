#!/usr/bin/env python3
"""Fetch domain lists from fatyzzz/max-list latest release and build geosite.dat."""

from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

BASE_URL = "https://github.com/fatyzzz/max-list/releases/latest/download"
SOURCE_FILES = (
    "ip-check-formatted.txt",
)
TAG_NAME = "MAXBLOCKLIST"
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "geosite.dat"

DOMAIN_TYPE_DOMAIN = 2  # Matches domain and all subdomains (v2ray/xray)
DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def encode_varint(value: int) -> bytes:
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def encode_bytes_field(field_num: int, payload: bytes) -> bytes:
    tag = (field_num << 3) | 2
    return encode_varint(tag) + encode_varint(len(payload)) + payload


def encode_varint_field(field_num: int, value: int) -> bytes:
    tag = (field_num << 3) | 0
    return encode_varint(tag) + encode_varint(value)


def normalize_domain(raw_line: str) -> str | None:
    line = raw_line.strip()
    if not line or line.startswith("#"):
        return None
    # Strip inline comments if present
    line = line.split("#", 1)[0].strip()
    if not line:
        return None

    # Parse URL or host/path into a clean hostname
    if "://" in line:
        host = urlsplit(line).hostname or ""
    else:
        host = urlsplit(f"//{line}").hostname or ""

    host = host.strip().strip(".").lower()
    if not host or not DOMAIN_RE.match(host):
        return None
    return host


def fetch_domains(url: str) -> set[str]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "max-list-geo-builder/1.0"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode("utf-8", errors="replace")

    domains: set[str] = set()
    for line in text.splitlines():
        domain = normalize_domain(line)
        if domain:
            domains.add(domain)
    return domains


def build_geosite_dat(tag: str, domains: list[str]) -> bytes:
    site_payload = bytearray()
    # Field 1 (country_code) comes first for broad GeoSite parser compatibility
    site_payload += encode_bytes_field(1, tag.upper().encode("utf-8"))
    for domain in domains:
        domain_msg = encode_varint_field(1, DOMAIN_TYPE_DOMAIN) + encode_bytes_field(
            2, domain.encode("utf-8")
        )
        site_payload += encode_bytes_field(2, domain_msg)
    return encode_bytes_field(1, bytes(site_payload))


def verify_geosite_dat(blob: bytes, expected_tag: str, expected_domains: list[str]) -> None:
    """Parse back and verify the generated v2ray/xray GeoSiteList protobuf blob."""
    def read_varint(buf: bytes, pos: int) -> tuple[int, int]:
        val = 0
        shift = 0
        while pos < len(buf):
            b = buf[pos]
            pos += 1
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                return val, pos
            shift += 7
        raise ValueError("Truncated varint")

    assert blob[0] == 0x0A, "Top-level GeoSiteList entry must start with 0x0A"
    body_len, pos = read_varint(blob, 1)
    assert pos + body_len == len(blob), "Unexpected trailing bytes"
    body = blob[pos : pos + body_len]

    assert body[0] == 0x0A, "GeoSite entry must start with country_code field (0x0A)"
    code_len, p = read_varint(body, 1)
    code = body[p : p + code_len].decode("utf-8")
    assert code == expected_tag.upper(), f"Tag mismatch: {code} != {expected_tag.upper()}"
    p += code_len

    parsed_domains: list[str] = []
    while p < len(body):
        assert body[p] == 0x12, f"Expected Domain field (0x12), got {body[p]:#x}"
        dlen, p = read_varint(body, p + 1)
        dmsg = body[p : p + dlen]
        p += dlen

        dp = 0
        dtype = 0
        dval = None
        while dp < len(dmsg):
            ftag, dp = read_varint(dmsg, dp)
            fnum, wtype = ftag >> 3, ftag & 7
            if wtype == 0:
                val, dp = read_varint(dmsg, dp)
                if fnum == 1:
                    dtype = val
            elif wtype == 2:
                slen, dp = read_varint(dmsg, dp)
                raw = dmsg[dp : dp + slen]
                dp += slen
                if fnum == 2:
                    dval = raw.decode("utf-8")
            else:
                raise ValueError(f"Unsupported wire type {wtype}")
        assert dtype == DOMAIN_TYPE_DOMAIN, f"Unexpected domain type: {dtype}"
        assert dval is not None, "Missing domain value"
        parsed_domains.append(dval)

    assert parsed_domains == expected_domains, "Parsed domains do not match input"


def main() -> int:
    all_domains: set[str] = set()
    for filename in SOURCE_FILES:
        url = f"{BASE_URL}/{filename}"
        fetched = fetch_domains(url)
        print(f"Fetched {len(fetched)} domains from {filename}")
        all_domains.update(fetched)

    sorted_domains = sorted(all_domains)
    if not sorted_domains:
        print("Error: no domains extracted from upstream release.", file=sys.stderr)
        return 1

    blob = build_geosite_dat(TAG_NAME, sorted_domains)
    verify_geosite_dat(blob, TAG_NAME, sorted_domains)

    OUTPUT_PATH.write_bytes(blob)
    print(f"Wrote {OUTPUT_PATH.name} ({len(blob)} bytes, tag={TAG_NAME}, {len(sorted_domains)} domains):")
    for d in sorted_domains:
        print(f"  - {d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

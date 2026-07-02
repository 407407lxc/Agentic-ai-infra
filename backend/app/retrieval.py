from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from uuid import uuid4

from .models import (
    RetrievalKeyInstruction,
    RetrievalMemoryItem,
    RetrievalPackageRequirement,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalSource,
)


USER_AGENT = "agentic-ai-infra-retrieval/0.1 (+safe-readonly)"
SEARCH_TIMEOUT_SECONDS = 6
FETCH_TIMEOUT_SECONDS = 10


class _ReadableHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._title_depth = 0
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001 - HTMLParser typing is loose.
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip_depth += 1
        if tag == "title":
            self._title_depth += 1
        if tag in {"p", "br", "li", "div", "section", "h1", "h2", "h3", "pre", "code", "tr"}:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self._skip_depth:
            self._skip_depth -= 1
        if tag == "title" and self._title_depth:
            self._title_depth -= 1
        if tag in {"p", "li", "pre", "code", "tr", "h1", "h2", "h3"}:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        cleaned = html.unescape(data).strip()
        if not cleaned:
            return
        if self._title_depth:
            self.title_parts.append(cleaned)
        self.text_parts.append(cleaned)
        self.text_parts.append(" ")

    @property
    def title(self) -> str:
        return _squash(" ".join(self.title_parts))

    @property
    def text(self) -> str:
        return _squash("\n".join(self.text_parts))


def _squash(value: str) -> str:
    value = re.sub(r"[ \t\r\f\v]+", " ", value)
    value = re.sub(r"\n\s+", "\n", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


class OnlineRetrievalService:
    """Safe read-only online retrieval plus compact run memory."""

    def __init__(self) -> None:
        self._memory: dict[str, RetrievalMemoryItem] = {}

    def retrieve(self, request: RetrievalRequest) -> RetrievalResponse:
        warnings: list[str] = []
        if request.url:
            source, text = self._fetch_page(request.url, request.maxBytes, "fetched-page")
            key_instructions = self._extract_key_instructions(text, source.url)
            package_requirements = self._extract_package_requirements(text, source.url)
            response = RetrievalResponse(
                query=request.query,
                mode="fetch",
                online=True,
                sources=[source],
                keyInstructions=key_instructions,
                packageRequirements=package_requirements,
                warnings=warnings,
            )
            return self._remember_if_needed(request, response)

        candidates = self._search_source_catalog(request.query, request.maxResults, request.maxBytes, warnings)
        if not candidates:
            candidates = self._search_duckduckgo(request.query, request.maxResults, warnings)

        fetched_sources: list[RetrievalSource] = []
        key_instructions: list[RetrievalKeyInstruction] = []
        package_requirements: list[RetrievalPackageRequirement] = []
        for candidate in candidates[: request.maxResults]:
            try:
                source, text = self._fetch_page(candidate.url, request.maxBytes, candidate.sourceType)
            except ValueError as exc:
                warnings.append(str(exc))
                fetched_sources.append(candidate)
                continue
            except RuntimeError as exc:
                warnings.append(str(exc))
                fetched_sources.append(candidate)
                continue
            if not source.title and candidate.title:
                source.title = candidate.title
            if not source.snippet and candidate.snippet:
                source.snippet = candidate.snippet
            source.score = max(source.score, candidate.score)
            fetched_sources.append(source)
            key_instructions.extend(self._extract_key_instructions(text, source.url))
            package_requirements.extend(self._extract_package_requirements(text, source.url))

        response = RetrievalResponse(
            query=request.query,
            mode="search",
            online=bool(fetched_sources),
            sources=fetched_sources,
            keyInstructions=_dedupe_instructions(key_instructions)[:12],
            packageRequirements=_dedupe_requirements(package_requirements)[:120],
            warnings=warnings,
        )
        return self._remember_if_needed(request, response)

    def list_memory(
        self,
        *,
        workflow_id: str | None = None,
        run_id: str | None = None,
        block_id: str | None = None,
    ) -> list[RetrievalMemoryItem]:
        items = list(self._memory.values())
        if workflow_id:
            items = [item for item in items if item.workflowId == workflow_id]
        if run_id:
            items = [item for item in items if item.runId == run_id]
        if block_id:
            items = [item for item in items if item.blockId == block_id]
        return sorted(items, key=lambda item: item.createdAt)

    def compact_memory(self, *, workflow_id: str | None = None, run_id: str | None = None, limit: int = 8) -> list[dict]:
        items = self.list_memory(workflow_id=workflow_id, run_id=run_id)[-limit:]
        return [
            {
                "id": item.id,
                "query": item.query,
                "purpose": item.purpose,
                "blockId": item.blockId,
                "sources": [source.url for source in item.sources[:3]],
                "keyInstructions": [instruction.text for instruction in item.keyInstructions[:8]],
                "packageRequirements": [requirement.raw for requirement in item.packageRequirements[:20]],
            }
            for item in items
        ]

    def compact_context_memory(self, *, workflow_id: str, run_id: str, limit: int = 8) -> list[dict]:
        items = [
            item
            for item in self._memory.values()
            if item.workflowId == workflow_id and (item.runId is None or item.runId == run_id)
        ]
        items = sorted(items, key=lambda item: item.createdAt)[-limit:]
        return [
            {
                "id": item.id,
                "query": item.query,
                "purpose": item.purpose,
                "blockId": item.blockId,
                "sources": [source.url for source in item.sources[:3]],
                "keyInstructions": [instruction.text for instruction in item.keyInstructions[:8]],
                "packageRequirements": [requirement.raw for requirement in item.packageRequirements[:20]],
            }
            for item in items
        ]

    def clear(self) -> None:
        self._memory.clear()

    def _remember_if_needed(self, request: RetrievalRequest, response: RetrievalResponse) -> RetrievalResponse:
        if not request.remember:
            return response
        item = RetrievalMemoryItem(
            id=f"retrieval-{uuid4().hex[:10]}",
            query=request.query,
            purpose=request.purpose,
            workflowId=request.workflowId,
            runId=request.runId,
            blockId=request.blockId,
            sources=response.sources,
            keyInstructions=response.keyInstructions,
            packageRequirements=response.packageRequirements,
        )
        self._memory[item.id] = item
        response.memoryItem = item
        return response

    def _search_duckduckgo(self, query: str, limit: int, warnings: list[str]) -> list[RetrievalSource]:
        url = "https://duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
        try:
            _, body = self._fetch_bytes(url, 500_000, SEARCH_TIMEOUT_SECONDS)
        except RuntimeError as exc:
            warnings.append(f"generic search unavailable: {exc}")
            return []

        html_text = body.decode("utf-8", errors="replace")
        matches = re.findall(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html_text, flags=re.IGNORECASE | re.DOTALL)
        results: list[RetrievalSource] = []
        for raw_url, raw_title in matches:
            result_url = self._unwrap_duckduckgo_url(html.unescape(raw_url))
            if not result_url:
                continue
            title = _strip_tags(raw_title)
            if self._is_safe_public_url(result_url):
                results.append(
                    RetrievalSource(
                        url=result_url,
                        title=title or result_url,
                        snippet="Search result selected for follow-up retrieval.",
                        sourceType="search-result",
                        score=self._score_url(result_url, query),
                    )
                )
            if len(results) >= limit:
                break
        return sorted(results, key=lambda item: item.score, reverse=True)

    def _search_source_catalog(self, query: str, limit: int, max_bytes: int, warnings: list[str]) -> list[RetrievalSource]:
        tokens = _query_tokens(query)
        catalogs = [
            {
                "name": "vLLM docs",
                "tokens": {"vllm", "serving", "installation", "cuda", "pytorch", "inference"},
                "sitemap": "https://docs.vllm.ai/en/latest/sitemap.xml",
                "urls": [
                    "https://docs.vllm.ai/en/latest/getting_started/installation.html",
                    "https://docs.vllm.ai/en/latest/getting_started/quickstart.html",
                    "https://raw.githubusercontent.com/vllm-project/vllm/main/README.md",
                    "https://pypi.org/pypi/vllm/json",
                ],
            },
            {
                "name": "PyTorch docs",
                "tokens": {"pytorch", "torch", "cuda", "python"},
                "sitemap": "https://pytorch.org/docs/stable/sitemap.xml",
                "urls": ["https://pytorch.org/get-started/locally/"],
            },
        ]
        selected = [catalog for catalog in catalogs if tokens & catalog["tokens"]]
        results: list[RetrievalSource] = []
        for catalog in selected:
            for package_url in self._package_metadata_urls(query):
                results.append(
                    RetrievalSource(
                        url=package_url,
                        title=package_url.rsplit("/", 2)[-2] if package_url.endswith("/json") else package_url.rsplit("/", 1)[-1],
                        snippet="Versioned package metadata selected from query.",
                        sourceType="package-metadata",
                        score=5.0,
                    )
                )
            for seed_url in catalog.get("urls", []):
                seed_score = max(self._score_url(seed_url, query), 0.1) + 2.0
                if "githubusercontent.com" in seed_url:
                    seed_score += 1.0
                results.append(
                    RetrievalSource(
                        url=seed_url,
                        title=seed_url.rsplit("/", 1)[-1] or catalog["name"],
                        snippet=f"Seeded from {catalog['name']} online source catalog.",
                        sourceType="source-catalog",
                        score=seed_score,
                    )
                )
            if len(results) >= limit:
                break
            try:
                _, body = self._fetch_bytes(catalog["sitemap"], min(max_bytes, 500_000), SEARCH_TIMEOUT_SECONDS)
            except RuntimeError as exc:
                warnings.append(f"{catalog['name']} source catalog unavailable: {exc}")
                continue
            urls = re.findall(rb"<loc>(.*?)</loc>", body, flags=re.IGNORECASE)
            for raw_url in urls:
                decoded = html.unescape(raw_url.decode("utf-8", errors="replace")).strip()
                score = self._score_url(decoded, query)
                if score <= 0:
                    continue
                results.append(
                    RetrievalSource(
                        url=decoded,
                        title=decoded.rsplit("/", 1)[-1] or catalog["name"],
                        snippet=f"Discovered from {catalog['name']} online source catalog.",
                        sourceType="source-catalog",
                        score=score,
                    )
                )
        return sorted(results, key=lambda item: item.score, reverse=True)[:limit]

    def _fetch_page(self, url: str, max_bytes: int, source_type: str) -> tuple[RetrievalSource, str]:
        final_url, body = self._fetch_bytes(url, max_bytes, FETCH_TIMEOUT_SECONDS)
        content = body.decode("utf-8", errors="replace")
        if self._looks_like_json(content):
            text = self._json_to_text(content, final_url)
            title = final_url.rsplit("/", 1)[-1] or final_url
        elif "<html" in content[:1000].lower() or "</" in content[:5000]:
            parser = _ReadableHTMLParser()
            parser.feed(content)
            text = parser.text
            title = parser.title or final_url
        else:
            text = _squash(content)
            title = final_url.rsplit("/", 1)[-1] or final_url
        snippet = text[:420]
        return (
            RetrievalSource(
                url=final_url,
                title=title[:180],
                snippet=snippet,
                sourceType=source_type,  # type: ignore[arg-type]
                score=0,
                downloadedBytes=len(body),
            ),
            text,
        )

    def _fetch_bytes(self, url: str, max_bytes: int, timeout: int) -> tuple[str, bytes]:
        if not self._is_safe_public_url(url):
            raise ValueError(f"Unsafe or non-public retrieval URL blocked: {url}")
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain,application/json,*/*;q=0.5"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    body = body[:max_bytes]
                final_url = response.geturl()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{url} returned HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"{url} failed: {exc.reason}") from exc
        except TimeoutError as exc:
            raise RuntimeError(f"{url} timed out while downloading") from exc
        except socket.timeout as exc:
            raise RuntimeError(f"{url} timed out while downloading") from exc
        if not body:
            raise RuntimeError(f"{url} returned an empty response")
        return final_url, body

    def _is_safe_public_url(self, url: str) -> bool:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        hostname = parsed.hostname.strip("[]")
        try:
            ip = ipaddress.ip_address(hostname)
            return _is_public_ip(ip)
        except ValueError:
            pass
        if hostname.lower() in {"localhost", "localhost.localdomain"}:
            return False
        try:
            addresses = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
        except socket.gaierror:
            return True
        for address in addresses:
            ip_value = address[4][0]
            try:
                if not _is_public_ip(ipaddress.ip_address(ip_value)):
                    return False
            except ValueError:
                return False
        return True

    def _unwrap_duckduckgo_url(self, value: str) -> str | None:
        if value.startswith("//"):
            value = "https:" + value
        parsed = urllib.parse.urlparse(value)
        if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
            query = urllib.parse.parse_qs(parsed.query)
            target = query.get("uddg", [None])[0]
            return target
        return value if parsed.scheme in {"http", "https"} else None

    def _score_url(self, url: str, query: str) -> float:
        normalized_url = url.lower()
        tokens = _query_tokens(query)
        if not tokens:
            return 0
        score = sum(1.0 for token in tokens if token in normalized_url)
        if "install" in normalized_url or "installation" in normalized_url:
            score += 2.0
        if "getting_started" in normalized_url or "serving" in normalized_url:
            score += 1.0
        return score / max(len(tokens), 1)

    def _package_metadata_urls(self, query: str) -> list[str]:
        lowered = query.lower()
        urls: list[str] = []
        if "vllm" not in lowered:
            return urls
        version_match = re.search(r"\bvllm\s*(?:==|=|version|v)?\s*(\d+\.\d+(?:\.\d+)?)\b", lowered)
        version = version_match.group(1) if version_match else None
        if version and version.count(".") == 1:
            version = f"{version}.0"
        if version:
            urls.append(f"https://pypi.org/pypi/vllm/{version}/json")
        urls.append("https://pypi.org/pypi/vllm/json")
        return urls

    def _looks_like_json(self, content: str) -> bool:
        stripped = content.lstrip()
        return stripped.startswith("{") or stripped.startswith("[")

    def _json_to_text(self, content: str, source_url: str) -> str:
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            return _squash(content)
        if isinstance(payload, dict) and isinstance(payload.get("info"), dict):
            info = payload["info"]
            parts = [
                f"package: {info.get('name')}",
                f"version: {info.get('version')}",
                f"requires_python: {info.get('requires_python')}",
                "requires_dist:",
            ]
            parts.extend(str(item) for item in info.get("requires_dist") or [])
            return "\n".join(parts)
        return _squash(json.dumps(payload, ensure_ascii=False)[:50000])

    def _extract_key_instructions(self, text: str, source_url: str) -> list[RetrievalKeyInstruction]:
        candidates: list[RetrievalKeyInstruction] = []
        patterns: list[tuple[str, str, float]] = [
            ("install", r"(?i)\b(?:uv\s+)?pip(?:3)?\s+install\s+[^\n]{1,180}", 0.9),
            ("install", r"(?i)\bconda\s+(?:create|install)\s+[^\n]{1,180}", 0.85),
            ("serve", r"(?i)\bvllm\s+serve\s+[^\n]{1,180}", 0.9),
            ("serve", r"(?i)\bpython\s+-m\s+vllm[^\n]{1,180}", 0.85),
            ("configure", r"(?i)\b(?:export|set)\s+[A-Z0-9_]{2,}=[^\n]{1,160}", 0.7),
            ("verify", r"(?i)\bcurl\s+[^\n]{1,220}", 0.75),
            ("compatibility", r"(?i)\b(?:CUDA|PyTorch|Python)\b[^\n]{1,180}\b(?:required|requires|support|version|compatible|install|wheel)[^\n]{0,120}", 0.7),
            ("warning", r"(?i)\b(?:not supported|unsupported|required|must|recommended)\b[^\n]{1,220}", 0.55),
        ]
        for kind, pattern, confidence in patterns:
            for match in re.finditer(pattern, text):
                instruction = _clean_instruction(match.group(0))
                if len(instruction) < 12:
                    continue
                candidates.append(RetrievalKeyInstruction(text=instruction[:360], sourceUrl=source_url, kind=kind, confidence=confidence))
        return _dedupe_instructions(candidates)

    def _extract_package_requirements(self, text: str, source_url: str) -> list[RetrievalPackageRequirement]:
        requirements: list[RetrievalPackageRequirement] = []
        for raw in _requirement_lines(text):
            parsed = _parse_requirement(raw, source_url)
            if parsed:
                requirements.append(parsed)
        return _dedupe_requirements(requirements)


def _is_public_ip(value: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return not (value.is_private or value.is_loopback or value.is_link_local or value.is_multicast or value.is_reserved or value.is_unspecified)


def _query_tokens(query: str) -> set[str]:
    stop = {"the", "and", "for", "with", "how", "what", "配置", "环境", "安装", "部署"}
    return {token for token in re.findall(r"[a-z0-9][a-z0-9_.+-]{1,}", query.lower()) if token not in stop}


def _strip_tags(value: str) -> str:
    return _squash(re.sub(r"<.*?>", " ", html.unescape(value), flags=re.DOTALL))


def _clean_instruction(value: str) -> str:
    value = html.unescape(value)
    value = value.replace("\\n", "\n").replace("\\t", "\t")
    value = re.sub(r"\s+", " ", value)
    value = re.sub(r"\s+([,.;:])", r"\1", value)
    return value.strip(" -`'")


def _dedupe_instructions(items: list[RetrievalKeyInstruction]) -> list[RetrievalKeyInstruction]:
    seen: set[str] = set()
    deduped: list[RetrievalKeyInstruction] = []
    for item in items:
        key = item.text.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return sorted(deduped, key=lambda item: item.confidence, reverse=True)


def _requirement_lines(text: str) -> list[str]:
    lines: list[str] = []
    for line in text.splitlines():
        cleaned = _clean_instruction(line).rstrip(",")
        if not cleaned or cleaned.lower() in {"requires_dist:", "requires_dist"}:
            continue
        if cleaned.lower().startswith(("package:", "version:", "requires_python:")):
            continue
        if re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(?:\[[A-Za-z0-9_, .-]+\])?\s*(?:[<>=!~]=?[^; ]*)?(?:\s*,\s*[<>=!~]=?[^; ]*)?(?:\s*;.+)?$", cleaned):
            lines.append(cleaned)
    return lines


def _parse_requirement(raw: str, source_url: str) -> RetrievalPackageRequirement | None:
    raw = _clean_instruction(raw).rstrip(",")
    if not raw:
        return None
    requirement_part, marker = (raw.split(";", 1) + [None])[:2] if ";" in raw else (raw, None)
    requirement_part = requirement_part.strip()
    marker = marker.strip() if isinstance(marker, str) else None
    match = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)(?:\[([A-Za-z0-9_, .-]+)\])?\s*(.*)$", requirement_part)
    if not match:
        return None
    name = match.group(1)
    extras = [item.strip() for item in (match.group(2) or "").split(",") if item.strip()]
    specifier = (match.group(3) or "").strip() or None
    if specifier and not re.search(r"[<>=!~]", specifier):
        specifier = None
    return RetrievalPackageRequirement(name=name, specifier=specifier, marker=marker, extras=extras, raw=raw, sourceUrl=source_url)


def _dedupe_requirements(items: list[RetrievalPackageRequirement]) -> list[RetrievalPackageRequirement]:
    seen: set[tuple[str, str | None, str | None]] = set()
    deduped: list[RetrievalPackageRequirement] = []
    for item in items:
        key = (item.name.lower().replace("_", "-"), item.specifier, item.marker)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return sorted(deduped, key=lambda item: (item.name.lower(), item.specifier or "", item.marker or ""))

"""Network lookups and discovery of project test commands."""

import json
import tomllib
from hashlib import sha256
from os import getenv
from urllib.parse import urljoin

import httpx
from markdownify import MarkdownConverter

from .classifier import classify_action
from .permissions import PermissionDenied


def http_url(value):
    url = httpx.URL(value)
    if url.scheme not in ("http", "https") or not url.host or url.userinfo:
        raise ValueError("请输入不包含凭据的 HTTP 或 HTTPS 地址")
    return url


def search_location(configured=""):
    return configured or getenv("LIANCODE_SEARXNG_URL", "").strip()


async def search_results(client, endpoint, query, limit):
    endpoint = endpoint.rstrip("/")
    if not endpoint:
        return [], "尚未配置 SearXNG"
    try:
        url = http_url(endpoint)
        if url.query or url.fragment:
            raise ValueError
    except (ValueError, httpx.InvalidURL):
        return [], "SearXNG 地址无效，请填写不含凭据和查询参数的 HTTP(S) 地址"
    if not url.path.endswith("/search"):
        url = url.copy_with(path=url.path.rstrip("/") + "/search")
    try:
        response = await client.get(url, params={"q": query, "format": "json"}, timeout=8)
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        return [], f"SearXNG 返回 HTTP {status}。请检查地址、访问权限和 JSON 输出设置"
    except httpx.TimeoutException:
        return [], "连接 SearXNG 超时，请检查服务、网络或代理"
    except httpx.RequestError:
        return [], "无法连接 SearXNG，请检查地址、证书或代理"
    try:
        rows = response.json()["results"]
        if not isinstance(rows, list):
            raise ValueError
        results = [row for row in rows if isinstance(row, dict) and isinstance(row.get("title"), str)
                   and isinstance(row.get("url"), str)][:limit]
    except (ValueError, TypeError, KeyError):
        return [], "SearXNG 未返回有效的 JSON 结果，请在服务端启用 JSON 输出"
    return results, None


async def web_search(client, query, limit, *, configured="", event=None):
    results, error = await search_results(client, search_location(configured), query, limit)
    if error:
        message = f"{error}。打开「设置 → 联网搜索」配置并测试。已有网页地址时，可用 fetch_url 读取。"
        if event:
            event("search_diagnostic", {"message": message})
        return message
    return "\n\n".join(f"{row['title']}\n{row['url']}\n{row.get('content', '')}" for row in results) or "无搜索结果"


async def fetch_url(client, url):
    limit = 512 * 1024
    async with client.stream("GET", http_url(url), follow_redirects=True) as response:
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "").partition(";")[0].lower()
        if not (content_type.startswith("text/") or content_type in ("", "application/xhtml+xml")):
            raise ValueError("仅支持 HTML 和文本页面")
        content = bytearray()
        async for chunk in response.aiter_bytes(32_768):
            content.extend(chunk[:limit - len(content)])
            if len(content) == limit:
                break
        page = content.decode(response.encoding or "utf-8", errors="replace")
        final_url = str(response.url)
    if content_type in ("text/html", "application/xhtml+xml"):
        class PageMarkdown(MarkdownConverter):
            def convert_a(self, el, text, parent_tags):
                if href := el.get("href"):
                    target = urljoin(final_url, href)
                    if httpx.URL(target).scheme not in ("http", "https"):
                        return text
                    el["href"] = target
                return super().convert_a(el, text, parent_tags)

            def convert_script(self, el, text, parent_tags):
                return ""

            convert_style = convert_script
            convert_noscript = convert_script

            def convert_img(self, el, text, parent_tags):
                return el.get("alt", "")

        page = PageMarkdown(heading_style="ATX", bullets="-").convert(page)
    return page + ("\n[页面超过读取上限]" if len(content) == limit else "")


def detect_tests(path):
    """Return the runner, printable command, declared scripts and approval fingerprint."""
    manifest = path / "package.json"
    pyproject = path / "pyproject.toml"
    if manifest.is_file():
        package = json.loads(manifest.read_text(encoding="utf-8-sig"))
        scripts = package.get("scripts", {})
        if scripts.get("test"):
            manager = package.get("packageManager", "").partition("@")[0]
            if manager not in ("npm", "pnpm", "yarn", "bun"):
                manager = next((name for name, files in (
                    ("pnpm", ("pnpm-lock.yaml",)), ("yarn", ("yarn.lock",)), ("bun", ("bun.lock", "bun.lockb")),
                ) if any((path / file).is_file() for file in files)), "npm")
            declaration = {key: scripts[key] for key in ("pretest", "test", "posttest") if key in scripts}
            if any(classify_action("command", command=script) == "never" for script in declaration.values()):
                raise PermissionDenied("测试脚本包含禁止执行的磁盘级命令")
            relevant = {key: package.get(key) for key in (
                "scripts", "dependencies", "devDependencies", "optionalDependencies", "overrides", "resolutions", "packageManager",
            )}
            configuration = sha256(json.dumps(relevant, sort_keys=True).encode())
            for name in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb", ".npmrc"):
                if (file := path / name).is_file():
                    configuration.update(name.encode() + b"\0" + sha256(file.read_bytes()).digest())
            return (manager, f"{manager} test",
                    "\n".join(f"{key}: {script}" for key, script in declaration.items()), configuration.hexdigest())
    files = [file for name in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini")
             if (file := path / name).is_file()]
    settings = tomllib.loads(pyproject.read_text(encoding="utf-8")) if pyproject.is_file() else {}
    if (path / "pytest.ini").is_file() or "pytest" in settings.get("tool", {}):
        runner, command = "pytest", "python -m pytest"
    elif (path / "tests").is_dir() and any((path / "tests").glob("test*.py")):
        runner, command = "unittest", "python -m unittest discover -s tests"
    else:
        raise ValueError("没有识别到测试入口。可使用运行命令工具指定测试命令。")
    fingerprint = sha256(b"\0".join(file.read_bytes() for file in files)).hexdigest()
    return runner, command, "", fingerprint

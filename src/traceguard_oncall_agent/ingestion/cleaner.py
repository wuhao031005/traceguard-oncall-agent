"""清洗 MinerU 解析生成的 Markdown 文档，输出到 data/cleaned_md/。"""

import re
from html.parser import HTMLParser
from pathlib import Path

from traceguard_oncall_agent.core.config import ROOT_DIR

_UI_NOISE_LINES = frozenset({
	"微信扫一扫",
	"QQ",
	"新浪微博",
	"复制链接 链接复制成功",
	"我的收藏",
	"分享",
	"点赞",
	"收藏",
	"评论",
})

_TRAILING_BOILERPLATE_HEADINGS = frozenset({
	"反馈",
	"参考",
	"参考资料",
})

_GENERIC_FENCE_LANGS = frozenset({
	"",
	"txt",
	"text",
	"gitattributes",
	"verilog",
	"css",
	"perl",
	"batch",
	"cmake",
	"makefile",
	"eml",
	"rst",
})

_LANG_ALIASES = {
	"shell": "bash",
	"sh": "bash",
}

_RE_INVISIBLE = re.compile(r"[\u200b-\u200f\ufeff\ufffd]")
_RE_IMAGE = re.compile(r"^!\[[^\]]*\]\([^)]+\)$")
_RE_UPDATE_TIME = re.compile(r"^最近更新时间[：:]\s*\d{4}-\d{2}-\d{2}")
_RE_SOURCE_LINE = re.compile(r"^来源[：:]\s*https?://\S+$")
_RE_CODE_LANG = re.compile(r"^代码语言[：:]\s*(\S+)$")
_RE_COPY_LINE = re.compile(r"^(?:#{1,6}\s*)?复制$")
_RE_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_RE_FENCE = re.compile(r"^```(.*)$")
_RE_HTML_TABLE = re.compile(r"<table\b[^>]*>.*?</table>", re.IGNORECASE | re.DOTALL)
_RE_PROMO_LINE = re.compile(r"^(?:关注我的博客|.+全栈开发者\s*\|)")
_RE_MD_ESCAPE = re.compile(r"\\([_\*\$])")
_RE_ESCAPED_BULLET = re.compile(r"^\\-\s+")


class _HTMLTableParser(HTMLParser):
	"""将 MinerU 输出的简单 HTML <table> 解析为二维字符串列表。"""

	def __init__(self) -> None:
		super().__init__()
		self.rows: list[list[str]] = []
		self._current_row: list[str] | None = None
		self._current_cell: list[str] | None = None

	def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
		tag = tag.lower()
		if tag == "tr":
			self._current_row = []
		elif tag in ("td", "th") and self._current_row is not None:
			self._current_cell = []
		elif tag == "br" and self._current_cell is not None:
			self._current_cell.append(" ")

	def handle_data(self, data: str) -> None:
		if self._current_cell is not None:
			self._current_cell.append(data)

	def handle_endtag(self, tag: str) -> None:
		tag = tag.lower()
		if tag in ("td", "th") and self._current_cell is not None and self._current_row is not None:
			cell_text = re.sub(r"\s+", " ", "".join(self._current_cell)).strip()
			self._current_row.append(cell_text.replace("|", r"\|"))
			self._current_cell = None
		elif tag == "tr" and self._current_row is not None:
			if any(self._current_row):
				self.rows.append(self._current_row)
			self._current_row = None


def _html_table_to_markdown(html_table: str) -> str:
	"""将单个 HTML <table> 转为 GFM Markdown 表格。"""
	parser = _HTMLTableParser()
	parser.feed(html_table)
	rows = parser.rows
	if not rows:
		return ""

	col_count = max(len(row) for row in rows)
	padded = [row + [""] * (col_count - len(row)) for row in rows]

	lines = [
		"| " + " | ".join(padded[0]) + " |",
		"| " + " | ".join(["---"] * col_count) + " |",
	]
	for row in padded[1:]:
		lines.append("| " + " | ".join(row) + " |")
	return "\n\n" + "\n".join(lines) + "\n\n"


def _normalize_lang(lang: str) -> str:
	lang = lang.strip().lower()
	return _LANG_ALIASES.get(lang, lang)


def _is_code_noise_block(body_lines: list[str]) -> tuple[bool, str | None]:
	"""判断 fenced block 是否仅包含“代码语言/复制/来源”噪声。"""
	non_empty = [line.strip() for line in body_lines if line.strip()]
	if not non_empty:
		return True, None

	lang: str | None = None
	all_noise = True
	for line in non_empty:
		match = _RE_CODE_LANG.match(line)
		if match:
			lang = _normalize_lang(match.group(1))
		elif _RE_COPY_LINE.match(line) or _RE_SOURCE_LINE.match(line):
			continue
		else:
			all_noise = False
			break
	return all_noise, (lang if all_noise else None)


def _resolve_fence_lang(current_lang: str, pending_lang: str | None) -> str:
	norm_current = _normalize_lang(current_lang)
	# 腾讯云博客常将未知代码块默认标为 javascript，跳过以免覆盖真实语言
	if pending_lang and pending_lang != "javascript" and norm_current in _GENERIC_FENCE_LANGS:
		return pending_lang
	return norm_current


def _strip_noise_and_normalize_fences(text: str) -> str:
	"""区分代码块内外，清理页面噪声、截断尾部固定栏目并修复代码块语言。"""
	lines = text.split("\n")
	out: list[str] = []
	in_fence = False
	fence_lang = ""
	fence_body: list[str] = []
	pending_lang: str | None = None
	in_toc = False

	def flush_fence(closed: bool) -> None:
		nonlocal pending_lang
		is_noise, block_lang = _is_code_noise_block(fence_body)
		if is_noise:
			if block_lang:
				pending_lang = block_lang
			return

		resolved_lang = _resolve_fence_lang(fence_lang, pending_lang)
		pending_lang = None
		out.append(f"```{resolved_lang}")
		out.extend(fence_body)
		if closed:
			out.append("```")

	for raw_line in lines:
		line = raw_line.rstrip()
		stripped = line.strip()

		if in_fence:
			if stripped == "```":
				flush_fence(closed=True)
				in_fence = False
				fence_lang = ""
				fence_body = []
			else:
				fence_body.append(line)
			continue

		fence_match = _RE_FENCE.match(stripped)
		if fence_match:
			in_fence = True
			fence_lang = fence_match.group(1)
			fence_body = []
			continue

		heading_match = _RE_HEADING.match(stripped)
		if heading_match:
			hashes, title = heading_match.group(1), heading_match.group(2).strip()
			normalized_title = title.rstrip("：:").strip()
			if normalized_title in _TRAILING_BOILERPLATE_HEADINGS:
				break
			if normalized_title == "本页目录":
				in_toc = True
				continue
			if normalized_title == "复制":
				continue
			in_toc = False
			out.append(f"{hashes} {title}")
			continue

		if in_toc:
			if stripped.endswith("。") or len(stripped) > 40:
				in_toc = False
			else:
				continue

		if not stripped:
			out.append("")
			continue

		code_lang_match = _RE_CODE_LANG.match(stripped)
		if code_lang_match:
			pending_lang = _normalize_lang(code_lang_match.group(1))
			continue

		if (
				_RE_COPY_LINE.match(stripped)
				or _RE_IMAGE.match(stripped)
				or _RE_UPDATE_TIME.match(stripped)
				or _RE_SOURCE_LINE.match(stripped)
				or _RE_PROMO_LINE.match(stripped)
				or stripped in _UI_NOISE_LINES
		):
			continue

		line = _RE_ESCAPED_BULLET.sub("- ", line)
		line = _RE_MD_ESCAPE.sub(r"\1", line)
		out.append(line)

	if in_fence:
		flush_fence(closed=False)

	return "\n".join(out)


def _dedupe_paragraphs_and_headings(text: str) -> str:
	"""去除滚动截图式 PDF 解析产生的重复长段落与重复标题。"""
	lines = text.split("\n")
	out: list[str] = []
	seen_paragraphs: list[str] = []
	in_fence = False
	para_buf: list[str] = []

	def is_duplicate_paragraph(para: str) -> bool:
		compact = re.sub(r"\s+", "", para)
		if len(compact) < 40:
			return False
		for prev in seen_paragraphs:
			if compact == prev or compact in prev:
				return True
		seen_paragraphs.append(compact)
		return False

	def flush_para() -> None:
		if not para_buf:
			return
		para_text = "\n".join(para_buf).strip()
		para_buf.clear()
		if not para_text:
			return
		if "\n" not in para_text and _RE_HEADING.match(para_text):
			last_non_empty = next((x for x in reversed(out) if x.strip()), "")
			if last_non_empty == para_text:
				return
			out.append(para_text)
			return
		last_non_empty = next((x.strip() for x in reversed(out) if x.strip()), "")
		last_heading = _RE_HEADING.match(last_non_empty)
		if last_heading and para_text == last_heading.group(2).strip():
			return
		if is_duplicate_paragraph(para_text):
			return
		out.append(para_text)

	for line in lines:
		stripped = line.strip()
		if stripped.startswith("```"):
			flush_para()
			in_fence = not in_fence
			out.append(line)
			continue

		if in_fence:
			out.append(line)
			continue

		if not stripped:
			flush_para()
			out.append("")
			continue

		if _RE_HEADING.match(stripped) or stripped.startswith("|"):
			flush_para()
			if _RE_HEADING.match(stripped):
				last_heading = next((x.strip() for x in reversed(out) if _RE_HEADING.match(x.strip())), "")
				if last_heading == stripped:
					continue
			out.append(line)
			continue

		para_buf.append(line)

	flush_para()
	return "\n".join(out)


def clean_markdown(text: str) -> str:
	"""清洗单份 MinerU 解析出的 Markdown 文本。"""
	text = text.replace("\r\n", "\n").replace("\r", "\n")
	text = text.replace("\u00a0", " ")
	text = _RE_INVISIBLE.sub("", text)
	text = _RE_HTML_TABLE.sub(lambda m: _html_table_to_markdown(m.group(0)), text)
	text = _strip_noise_and_normalize_fences(text)
	text = _dedupe_paragraphs_and_headings(text)
	text = re.sub(r"\n{3,}", "\n\n", text).strip()
	return f"{text}\n" if text else ""


def clean_file(parsed_md: Path, out_root: Path) -> Path:
	"""清洗单个 Markdown 文件并输出到 out_root / <同名>.md。"""
	if not parsed_md.is_file():
		raise FileNotFoundError(f"待清洗文件不存在：{parsed_md}")

	raw_text = parsed_md.read_text(encoding="utf-8")
	cleaned_text = clean_markdown(raw_text)

	out_root.mkdir(parents=True, exist_ok=True)
	out_path = out_root / parsed_md.name
	out_path.write_text(cleaned_text, encoding="utf-8")

	fence_count = cleaned_text.count("```")
	if fence_count % 2 != 0:
		print(f"[警告] {out_path.name} 代码块围栏未闭合 (count={fence_count})")
	if "<table" in cleaned_text.lower():
		print(f"[警告] {out_path.name} 仍残留 HTML <table> 标签")

	print(f"[完成] {out_path.name}: {len(raw_text)} -> {len(cleaned_text)} 字符")
	return out_path


def clean_all_markdowns(parsed_root: Path, out_root: Path) -> list[Path]:
	"""批量清洗目录下所有解析后的 Markdown 文件。"""
	md_files = sorted(parsed_root.rglob("*.md"))
	if not md_files:
		print(f"[提示] 目录中没有找到 Markdown 文件：{parsed_root}")
		return []

	return [clean_file(md_path, out_root) for md_path in md_files]


if __name__ == "__main__":
	clean_all_markdowns(ROOT_DIR / "data" / "parsed_md", ROOT_DIR / "data" / "cleaned_md")

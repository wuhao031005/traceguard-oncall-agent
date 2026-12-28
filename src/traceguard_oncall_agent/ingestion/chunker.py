import json
import re
from pathlib import Path

from traceguard_oncall_agent.core.config import ROOT_DIR

RE_HEADING = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)


def split_by_headings(text: str) -> list[dict[str, str]]:
	"""按照md标题切成多个片段"""
	sections: list[dict[str, str]] = []
	current_title = ""
	current_lines: list[str] = []
	in_fence = False  # 检查在不在代码块里面

	for line in text.split("\n"):
		if line.strip().startswith("```"):
			in_fence = not in_fence  # 反转代码块内部
			current_lines.append(line)
			continue

		match = None if in_fence else RE_HEADING.match(line.strip())
		if match:
			content = "\n".join(current_lines).strip()
			if content:
				sections.append({"title": current_title, "content": content})
			current_title = match.group(2).strip()
			current_lines = [line]
		else:
			current_lines.append(line)

	content = "\n".join(current_lines).strip()
	if content:
		sections.append({"title": current_title, "content": content})
	return sections


def split_into_atoms(text: str) -> list[str]:
	"""把一段markdown拆成原子块（完整代码/完整表格/普通段落）"""
	atoms: list[str] = []
	buf: list[str] = []
	in_fence = False
	in_table = False

	def flush() -> None:
		"""把缓冲区里的拼成一整块存入atoms，然后清空缓存"""
		block = "\n".join(buf).strip()
		buf.clear()
		if block:
			atoms.append(block)

	for line in text.split("\n"):
		stripped = line.strip()

		if in_fence:  # 正在代码块里，无视空行和竖线 收集
			buf.append(line)
			if stripped.startswith("```"):  # 遇到结束围栏
				in_fence = False
				flush()
			continue

		if stripped.startswith("```"):  # 刚遇到代码块开始围栏
			flush()
			in_fence = True
			in_table = False
			buf.append(line)
			continue

		if stripped.startswith("|"):  # 遇到表格行
			if not in_table:
				flush()
				in_table = True
			buf.append(line)
			continue

		if in_table:
			in_table = False
			flush()

		if not stripped:
			flush()
			continue

		buf.append(line)

	flush()
	return atoms


def pack_atoms(atoms: list[str], max_chars: int, overlap: bool = False) -> list[str]:
	"""贪心聚合原子块：单个超长原子块保留完整边界"""
	chunks: list[str] = []  # 储存的
	current: list[str] = []  # 临时缓冲
	current_len: int = 0

	for atom in atoms:
		atom_len = len(atom)
		add_len = atom_len if not current else atom_len + 2

		if current and current_len + add_len > max_chars:
			orphan = current.pop() if len(current) > 1 and current[-1].startswith("#") else None
			chunks.append("\n\n".join(current))
			if orphan:
				current = [orphan, atom]
				current_len = len(orphan) + 2 + atom_len
			elif overlap and len(current[-1]) <= max_chars // 2:
				last = current[-1]
				current = [last, atom]
				current_len = len(last) + 2 + atom_len
			else:
				current = [atom]
				current_len = atom_len

		else:
			current.append(atom)
			current_len += add_len

	if current:
		chunks.append("\n\n".join(current))

	return chunks


def build_parent_child(
		text: str,
		doc_id: str,
		parent_max: int = 1500,
		child_max: int = 400,
) -> tuple[list[dict], list[dict]]:
	"""将单篇清洗后的 markdown 切分成 parents 与带 parent_id 的 children """
	service = doc_id.split("_", 1)[0]
	sections = split_by_headings(text)
	all_atoms: list[str] = []
	for sec in sections:
		all_atoms.extend(split_into_atoms(sec["content"]))

	# 大窗口贪心聚合生成parent（不重叠）
	parent_texts = pack_atoms(all_atoms, max_chars=parent_max, overlap=False)

	parents: list[dict] = []  # 存放父块记录
	children: list[dict] = []  # 存放子块记录
	for p_idx, p_text in enumerate(parent_texts, 1):
		parent_id = f"{doc_id}_p{p_idx:03d}"
		first_line = p_text.splitlines()[0].lstrip("#").strip()
		title = first_line[:60]
		parents.append({
			"parent_id": parent_id,
			"doc_id": doc_id,
			"service": service,
			"title": title,
			"content": p_text,
		})
	# 每个parent内部再次拆原子块， 小窗口+重叠生成child
		c_texts = pack_atoms(split_into_atoms(p_text), max_chars=child_max, overlap=True)
		for c_idx, c_text in enumerate(c_texts, 1):
			children.append({
				"chunk_id": f"{parent_id}_c{c_idx:03d}",
				"parent_id": parent_id,
				"doc_id": doc_id,
				"service": service,
				"title": title,
				"content": c_text,
			})

	return parents, children


def _write_jsonl(path: Path, records: list[dict]) -> None:
	"""将字典列表按 JSONL 格式覆写到磁盘。"""
	lines = [json.dumps(r, ensure_ascii=False) for r in records]
	path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def chunk_all_markdowns(
		cleaned_root: Path,
		out_dir: Path,
		parent_max: int = 1500,
		child_max: int = 400,
) -> tuple[Path, Path]:
	"""批量切分清洗后的 Markdown，幂等输出 parents.jsonl 与 chunks.jsonl。"""
	md_files = sorted(cleaned_root.glob("*.md"))
	if not md_files:
		raise FileNotFoundError(f"目录中没有找到 .md 文件：{cleaned_root}")

	all_parents: list[dict] = []
	all_children: list[dict] = []
	for md_path in md_files:
		text = md_path.read_text(encoding="utf-8")
		parents, children = build_parent_child(
			text, doc_id=md_path.stem, parent_max=parent_max, child_max=child_max
		)
		all_parents.extend(parents)
		all_children.extend(children)
		print(f"[切分] {md_path.name}: {len(parents)} parents, {len(children)} children")

	out_dir.mkdir(parents=True, exist_ok=True)
	parents_path = out_dir / "parents.jsonl"
	chunks_path = out_dir / "chunks.jsonl"
	_write_jsonl(parents_path, all_parents)
	_write_jsonl(chunks_path, all_children)
	print(f"[完成] 总计 {len(all_parents)} parents, {len(all_children)} children -> {out_dir}")
	return parents_path, chunks_path


if __name__ == "__main__":
	chunk_all_markdowns(ROOT_DIR / "data" / "cleaned_md", ROOT_DIR / "data" / "chunks")

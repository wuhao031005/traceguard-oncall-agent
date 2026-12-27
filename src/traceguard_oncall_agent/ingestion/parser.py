import io
import shutil
import time
import zipfile
from pathlib import Path
import requests

from traceguard_oncall_agent.core.config import get_settings, ROOT_DIR

BASE_URL = "https://mineru.net/api/v4"


def parse_pdf(pdf_path: Path, out_root: Path, timeout: int = 600) -> Path:
	"""解析单份 PDF，返回生成的 Markdown 文件路径。
		Args:
	        pdf_path: 待解析的本地 PDF 文件路径。
	        out_root: 输出根目录，结果会解压到 out_root / <pdf同名目录> / <pdf同名>.md。
	        timeout: 轮询等待解析结果的最长秒数，默认 600 秒。
		Returns:
	        最终生成的 .md 文件 Path 对象。
	"""
	if not pdf_path.is_file():
		raise FileNotFoundError(f"pdf文件不存在：{pdf_path}")

	api_key = get_settings().mineru_api_key
	# 请求头
	headers = {
		"Content-Type": "application/json",
		"Authorization": f"Bearer {api_key}",
	}

	# 申请上传地址
	body = {
		"model_version": "vlm",
		"files": [
			{"name": pdf_path.name, "data_id": pdf_path.stem}  # x.stem去后缀名
		]
	}

	# 发请求
	res = requests.post(f"{BASE_URL}/file-urls/batch", headers=headers, json=body, timeout=30)
	res.raise_for_status()  # 返回状态码不是2xx时甩出异常

	# 上传pdf
	result = res.json()
	if result["code"] != 0:
		raise RuntimeError(f"申请上传地址错误：{result['msg']}")

	batch_id = result["data"]["batch_id"]
	upload_url = result["data"]["file_urls"][0]

	# with语句用完直接关闭
	with requests.Session() as session:
		session.trust_env = False

		upload_res = session.put(upload_url, data=pdf_path.read_bytes(), timeout=120)
	upload_res.raise_for_status()
	print(f"[上传成功]{pdf_path.name} batch_id = {batch_id}")

	# 轮询查询(配超时 防止卡死)
	poll_url = f"{BASE_URL}/extract-results/batch/{batch_id}"
	start_time = time.time()
	while True:
		if time.time() - start_time > timeout:
			raise TimeoutError(f"解析超时(>{timeout}s):{pdf_path.name}")
		try:
			poll_res = requests.get(poll_url, headers=headers, timeout=60)
		except requests.RequestException as exc:
			print(f"[{pdf_path.name}]网络错误，重试中:{exc}")
			time.sleep(3)
			continue

		if 500 <= poll_res.status_code < 600:
			print(f"[{pdf_path.name}]服务端异常{poll_res.status_code},重试中...")
			time.sleep(3)
			continue
		poll_res.raise_for_status()

		poll_data = poll_res.json()
		if poll_data["code"] != 0:
			raise RuntimeError(f"查询状态失败{poll_data.get('msg')}")
		item = poll_data["data"]["extract_result"][0]

		state = item["state"]
		print(f"[{pdf_path.name}]当前状态：{state}")

		if state == "done":
			zip_url = item["full_zip_url"]
			break

		if state == "failed":
			raise RuntimeError(f"解析失败{pdf_path.name}:{item.get('err_msg')}")

		time.sleep(3)  # 停顿一下避免频繁请求

	# 下载并在内存里解压
	out_dir = out_root / pdf_path.stem

	if out_dir.exists():
		shutil.rmtree(out_dir)

	# 自动创建缺失的父目录 已存在不会重复
	out_dir.mkdir(parents=True, exist_ok=True)

	zip_res = requests.get(zip_url, timeout=60)
	zip_res.raise_for_status()

	with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
		zf.extractall(out_dir)

	# 优先找mineru里的full.md
	full_md = out_dir / "full.md"
	if not full_md.exists():
		md_files = list(out_dir.rglob("*.md"))
		if not md_files:
			raise RuntimeError(f"解压后未找到.md文件：{out_dir}")
		full_md = md_files[0]

	final_md = full_md.rename(out_dir / f"{pdf_path.stem}.md")
	print(f"完成{final_md}")
	return final_md


def parse_all_pdfs(raw_dir: Path, out_root: Path, timeout: int = 600) -> list[Path]:
	"""批量解析目录下所有文件夹，并跳过已生成同名的md文件"""
	pdf_files = sorted(raw_dir.glob("*.pdf"))
	if not pdf_files:
		print(f"[提示]：目录中没有找到PDF文件：{raw_dir}")
		return []

	results: list[Path] = []
	for pdf_path in pdf_files:
		expected_md = out_root / pdf_path.stem / f"{pdf_path.stem}.md"
		if expected_md.exists():
			print(f"[跳过]已解析文件：{expected_md.name}")
			results.append(expected_md)
			continue

		results.append(parse_pdf(pdf_path, out_root, timeout=timeout))
	return results


if __name__ == "__main__":
	raw_docs_dir = ROOT_DIR / "data" / "raw_docs"
	parsed_md_dir = ROOT_DIR / "data" / "parsed_md"
	parse_all_pdfs(raw_docs_dir, parsed_md_dir)

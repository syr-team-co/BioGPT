#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
syropener.py
根据文件后缀/容器类型，抽样打开并提取“数据代表性文�?dataText)?
即使乱码也保留形态，用于后续?AI 生成 metaText/metadata?

用法:
  python syropener.py /path/to/file --max-chars 12000 --sample-lines 200 --seed 42

可选依?若存在则增强解析能力):
  pandas, anndata, h5py, pyreadr, pyarrow, openpyxl/xlrd
"""

import bz2
import gzip
import io
import json
import lzma
import os
import random
import re
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Iterable, Optional, Tuple

# ---------- 配置 ----------
DEFAULT_MAX_CHARS = 12000     # dataText 最长字?
DEFAULT_SAMPLE_LINES = 200    # 文本抽样行数上限
RANDOM_SEED = 42              # for deterministic sampling
RDS_SAFE_READ_BYTES = int(os.environ.get("RDS_SAFE_READ_BYTES", str(2 * 1024 * 1024 * 1024)))  # 2GB safe guard for .rds parsing

# 尝试导入可选库
try:
    import pandas as pd
except Exception:
    pd = None

try:
    import anndata as ad
except Exception:
    ad = None

try:
    import h5py
except Exception:
    h5py = None

try:
    import pyreadr
except Exception:
    pyreadr = None

try:
    import numpy as np
except Exception:
    np = None

# ---------- 小工?----------

def human_size(n: int) -> str:
    for unit in ["B","KB","MB","GB","TB"]:
        if n < 1024:
            return f"{n:.1f}{unit}" if unit!="B" else f"{n}{unit}"
        n /= 1024
    return f"{n:.1f}PB"

def open_maybe_compressed(fp: str) -> Tuple[io.BufferedReader, str]:
    """根据后缀返回一个二进制流和解压类型标记"""
    suf = fp.lower()
    if suf.endswith(".gz"):
        return gzip.open(fp, "rb"), "gz"
    if suf.endswith(".bz2"):
        return bz2.open(fp, "rb"), "bz2"
    if suf.endswith(".xz") or suf.endswith(".lzma"):
        return lzma.open(fp, "rb"), "xz"
    return open(fp, "rb"), "none"

def try_decodes(b: bytes) -> Tuple[str, str]:
    """Try multiple encodings; fallback keeps text shape for previews."""
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return b.decode(enc, errors="replace"), enc
        except Exception:
            continue
    # 理论上不会到?
    return b.decode("latin-1", errors="replace"), "latin-1"

def clamp(s: str, max_chars: int) -> str:
    if len(s) <= max_chars:
        return s
    return s[:max_chars] + f"\n...[Truncated to {max_chars} chars]"

def ascii_hex_preview(b: bytes, max_len: int = 512) -> str:
    chunk = b[:max_len]
    hex_part = " ".join(f"{x:02X}" for x in chunk)
    ascii_part = "".join(chr(x) if 32 <= x < 127 else "." for x in chunk)
    return f"[HEX {len(chunk)}B]\n{hex_part}\n[ASCII]\n{ascii_part}"

def head_tail_random_lines(lines: Iterable[str], want: int, seed: int) -> list:
    """优先 head/tail，再少量随机，给整体轮廓"""
    lines = list(lines)
    n = len(lines)
    if n <= want:
        return lines
    head_n = min(want // 3, 20)
    tail_n = min(want // 3, 20)
    mid_want = want - head_n - tail_n
    head = lines[:head_n]
    tail = lines[-tail_n:] if tail_n > 0 else []
    mid_pool = lines[head_n: max(head_n+500, n - tail_n)]  # 中段采样?
    rnd = random.Random(seed)
    mid = rnd.sample(mid_pool, k=min(mid_want, len(mid_pool)))
    return head + mid + tail

def guess_sep_from_sample(sample: str) -> Optional[str]:
    seps = [",", "\t", ";", "|"]
    votes = {s: sample.count(s) for s in seps}
    best = max(votes, key=votes.get)
    return best if votes[best] > 0 else None

def summarize_dataframe(df, max_cols=20, max_rows=20) -> str:
    try:
        colinfo = [f"{c}({str(t)})" for c,t in zip(df.columns, df.dtypes)]
    except Exception:
        colinfo = list(map(str, df.columns))
    text = []
    text.append(f"[DataFrame] shape={df.shape[0]} rows x {df.shape[1]} cols")
    if df.shape[1] > 0:
        text.append("columns(dtypes): " + ", ".join(colinfo[:max_cols]) + ("..." if len(colinfo)>max_cols else ""))
    try:
        preview = df.head(max_rows).to_csv(index=False)
        text.append("[head]\n" + preview)
    except Exception as e:
        text.append(f"[head: failed] {e}")
    return "\n".join(text)

# ---------- 各格式处?----------

def handle_plain_text(bio_f, max_chars, sample_lines, seed) -> Tuple[str, dict]:
    """Handle plain text by sampled lines plus lightweight column inference."""
    try:
        # 读取文件内容
        decoded, enc = try_decodes(bio_f.read())
        lines = decoded.splitlines()

        # 抽样数据
        picked = head_tail_random_lines(lines, want=sample_lines, seed=seed)
        data_text = f"[encoding={enc}] total_lines≈{len(lines)}\n" + "\n".join(picked)

        # 尝试推测列结构，主要是通过常见分隔符（tab, comma, etc.?
        # 自动检测分隔符（CSV、TSV等）
        sep = guess_sep_from_sample(decoded[:1000])
        if sep:
            # 如果找到分隔符，尝试推测列数和列?
            try:
                # 假设数据是表格格式，计算列数并预?
                sample_data = [line.split(sep) for line in lines[:sample_lines]]
                num_columns = len(sample_data[0]) if sample_data else 0
                column_preview = sample_data[0] if num_columns else []
                data_text += f"\n[Detected separator: {sep}] columns={num_columns} - Preview columns: {column_preview}"

                # 计算数值型列的简单统计信?
                numeric_stats = []
                for col_idx in range(num_columns):
                    try:
                        # 提取该列数据并尝试计算统计信?
                        col_data = [float(row[col_idx]) for row in sample_data if row[col_idx].replace('.', '', 1).isdigit()]
                        if col_data:
                            col_mean = sum(col_data) / len(col_data)
                            col_std = (sum((x - col_mean) ** 2 for x in col_data) / len(col_data)) ** 0.5
                            numeric_stats.append(f"Col-{col_idx} mean={col_mean:.2f}, std={col_std:.2f}")
                    except Exception:
                        # 如果不是数字类型，跳?
                        continue

                if numeric_stats:
                    data_text += "\n" + "\n".join(numeric_stats)

            except Exception as e:
                data_text += f"\n[Error detecting column stats] {str(e)}"

        # 最终返回数?
        return clamp(data_text, max_chars), {"encoding": enc, "total_lines": len(lines), 'parser': 'plain_text'}

    except Exception as e:
        return f"[plain_text read failed] {str(e)}", {"error": str(e)}


def handle_csv_tsv(bio_f, max_chars, sample_lines, seed, sep_hint=None) -> Tuple[str, dict]:
    """Handle CSV/TSV using pandas first, then text sampling fallback."""
    raw_bytes = bio_f.read()
    decoded, enc = try_decodes(raw_bytes)
    meta = {"encoding": enc, "parser": "pandas" if pd is not None else "csv.reader"}
    # 尝试 pandas
    if pd is not None:
        try:
            sep = sep_hint or guess_sep_from_sample(decoded[:2000]) or ","
            df = pd.read_csv(io.StringIO(decoded), sep=sep, nrows=200)
            text = [f"[csv/tsv via pandas] sep='{sep}'", summarize_dataframe(df)]
            return clamp("\n".join(text), max_chars), meta
        except Exception as e:
            meta["pandas_error"] = str(e)
    # 退化到文本抽样
    lines = decoded.splitlines()
    picked = head_tail_random_lines(lines, want=sample_lines, seed=seed)
    text = f"[csv/tsv text mode encoding={enc}] lines≈{len(lines)}\n" + "\n".join(picked)
    return clamp(text, max_chars), meta

def handle_json(bio_f, max_chars, sample_lines, seed) -> Tuple[str, dict]:
    raw = bio_f.read()
    decoded, enc = try_decodes(raw)
    meta = {"encoding": enc, "parser": "json"}
    # 尝试紧凑预览
    try:
        import json as _json
        obj = _json.loads(decoded)
        # 保持可读但限?
        pretty = _json.dumps(obj, ensure_ascii=False, indent=2)
        return clamp(pretty, max_chars), meta
    except Exception as e:
        meta["json_error"] = str(e)
        # 退化到行抽?
        lines = decoded.splitlines()
        picked = head_tail_random_lines(lines, want=sample_lines, seed=seed)
        return clamp("\n".join(picked), max_chars), meta

def handle_excel(path: str, max_chars: int) -> Tuple[str, dict]:
    if pd is None:
        return "[excel] pandas not available; cannot parse, showing binary header only.", {"parser":"none"}
    try:
        xl = pd.ExcelFile(path)
        sheets = xl.sheet_names
        text = [f"[excel] sheets: {sheets}"]
        for s in sheets[:3]:
            try:
                df = xl.parse(s, nrows=50)
                text.append(f"[sheet:{s}]")
                text.append(summarize_dataframe(df, max_rows=15))
            except Exception as e:
                text.append(f"[sheet:{s}] failed: {e}")
        return clamp("\n".join(text), max_chars), {"sheets": sheets, "parser": "pandas_excel"}
    except Exception as e:
        return f"[excel open failed] {e}", {"error": str(e), "parser": "error"}

def handle_parquet_feather(path: str, max_chars: int) -> Tuple[str, dict]:
    if pd is None:
        return "[parquet/feather] pandas/pyarrow not available.", {"parser":"none"}
    try:
        df = pd.read_parquet(path) if path.lower().endswith(".parquet") else pd.read_feather(path)
        return clamp(summarize_dataframe(df, max_rows=30), max_chars), {"rows": int(df.shape[0]), "cols": int(df.shape[1]), "parser": "pandas"}
    except Exception as e:
        return f"[parquet/feather read failed] {e}", {"error": str(e), "parser": "error"}

def handle_h5ad(path: str, max_chars: int) -> Tuple[str, dict]:
    if ad is None:
        return "[h5ad] anndata not available.", {"parser": "none"}

    try:
        # 读取 AnnData 文件
        a = ad.read_h5ad(path, backed="r")

        # 初始化文本输?
        text = [f"[h5ad] X shape={a.shape}"]

        # 处理 uns（存储全局元数据）
        if hasattr(a, 'uns'):
            uns_keys = list(a.uns.keys())
            text.append(f"[uns] keys={uns_keys}")

        # 处理 obsm（存储附加的矩阵?
        if hasattr(a, 'obsm'):
            obsm_keys = list(a.obsm.keys())
            text.append(f"[obsm] AxisArrays with keys: {obsm_keys}")
            # 提取 `spatial` 数据
            if 'spatial' in a.obsm:
                spatial_data = a.obsm['spatial']
                text.append(f"[spatial] shape={spatial_data.shape} dtype={str(spatial_data.dtype)}")

        # 处理 varm（存储基因相关的矩阵?
        if hasattr(a, 'varm'):
            varm_keys = list(a.varm.keys())
            text.append(f"[varm] AxisArrays with keys: {varm_keys}")

        # 处理 obsp（存储样本间?pairwise 关系?
        if hasattr(a, 'obsp'):
            obsp_keys = list(a.obsp.keys())
            text.append(f"[obsp] PairwiseArrays with keys: {obsp_keys}")

        # 处理 layers（通常存储不同的层数据，如原始数据、标准化数据等）
        if hasattr(a, 'layers') and a.layers:
            layers_keys = list(a.layers.keys())
            text.append(f"[layers] Layers with keys: {layers_keys}")

        # 处理 obs（样本的元数据）
        if hasattr(a, 'obs'):
            obs_keys = list(a.obs.columns)
            text.append(f"[obs] keys={obs_keys}")

        # 处理 var（基因的元数据）
        if hasattr(a, 'var'):
            var_keys = list(a.var.columns)
            text.append(f"[var] keys={var_keys}")

        # 预览矩阵 X（可能是 CSR/CSC 矩阵?
        try:
            X = a.X
            snippet = ""
            if hasattr(X, "shape"):
                r = min(5, X.shape[0])
                c = min(8, X.shape[1])
                snippet = str(X[:r, :c].toarray() if hasattr(X, "toarray") else X[:r, :c])
            text.append("[X head]\n" + snippet)
        except Exception as e:
            text.append(f"[X head failed] {e}")

        # 返回最终文本，限制输出字符?
        # 确保所有数据类型可序列?(Numpy int64 -> Python int)
        def clean_shape(s):
            return tuple(int(x) for x in s) if s else None

        meta = {
            'parser': 'anndata',
            'shape': clean_shape(a.shape),
            'uns': list(a.uns.keys()) if hasattr(a, 'uns') else None,
            'spatial': {
                'shape': clean_shape(a.obsm['spatial'].shape) if 'spatial' in a.obsm else None,
                'dtype': str(a.obsm['spatial'].dtype) if 'spatial' in a.obsm else None
            },
            'varm': list(a.varm.keys()) if hasattr(a, 'varm') else None,
            'obsp': list(a.obsp.keys()) if hasattr(a, 'obsp') else None,
            'obs': list(a.obs.columns) if hasattr(a, 'obs') else None,
            'var': list(a.var.columns) if hasattr(a, 'var') else None
        }

        return clamp("\n".join(text), max_chars), meta

    except Exception as e:
        return f"[h5ad read failed] {e}", {"error": str(e), "parser": "error"}

def handle_hdf5(path: str, max_chars: int) -> Tuple[str, dict]:
    if h5py is None:
        return "[hdf5] h5py not available.", {"parser": "none"}

    out = []
    meta = {"parser": "h5py"}  # 默认使用 h5py 作为解析?

    try:
        with h5py.File(path, "r") as h5:
            # 用来遍历 HDF5 文件，获取所有的数据集（DSET）和组（GROUP?
            def walk(name, obj):
                if isinstance(obj, h5py.Dataset):
                    out.append(f"[DSET] {name} shape={obj.shape} dtype={obj.dtype}")
                else:
                    out.append(f"[GROUP] {name}")
            h5.visititems(walk)

            # 预览第一个数据集
            for name, obj in h5.items():
                if isinstance(obj, h5py.Dataset):
                    arr = obj[tuple(slice(0,1) for _ in obj.shape)]  # 获取第一个切?
                    out.append(f"[PREVIEW] {name} slice=first-1 per axis -> {repr(arr)}")
                    break

        # 返回结果，加?parser
        return clamp("\n".join(out), max_chars), meta

    except Exception as e:
        return f"[hdf5 open failed] {e}", {"error": str(e), "parser": "error"}


def handle_rds(path: str, max_chars: int) -> Tuple[str, dict]:
    """Handle .rds with safe fallback for huge/complex objects."""

    def _rds_fallback(reason: str, parser: str = "rds_fallback") -> Tuple[str, dict]:
        try:
            size_bytes = int(os.path.getsize(path))
            size_h = human_size(size_bytes)
        except Exception:
            size_bytes = -1
            size_h = "unknown"

        head_hex = ""
        try:
            with open(path, "rb") as f:
                head = f.read(64)
            head_hex = " ".join(f"{x:02X}" for x in head)
        except Exception as read_err:
            head_hex = f"[head read failed] {read_err}"

        text = "\n".join(
            [
                "[rds] safe fallback preview",
                f"path: {path}",
                f"size_bytes: {size_bytes}",
                f"size_human: {size_h}",
                f"reason: {reason}",
                "note: skipped deep read to avoid OOM/timeout on large or complex RDS.",
                f"head_hex: {head_hex}",
            ]
        )
        meta = {
            "parser": parser,
            "reason": reason,
            "size_bytes": size_bytes,
            "safe_read_skipped": True,
        }
        return clamp(text, max_chars), meta

    size_bytes = int(os.path.getsize(path))
    if size_bytes >= RDS_SAFE_READ_BYTES:
        return _rds_fallback(f"file too large for safe in-process read (>= {RDS_SAFE_READ_BYTES} bytes)")

    texts = []
    info = {"parser": "pyreadr"}

    pyreadr_mod = None
    try:
        import pyreadr as pyreadr_mod  # type: ignore
    except Exception as e:
        texts.append(f"[pyreadr unavailable] {e}")

    if pyreadr_mod is not None:
        try:
            res = pyreadr_mod.read_r(path)
            for k, obj in res.items():
                texts.append(f"[$ {k} ] type={type(obj)}")
                try:
                    if pd is not None and isinstance(obj, pd.DataFrame):
                        texts.append(summarize_dataframe(obj, max_rows=20))
                        info[k] = {"type": "data.frame", "rows": int(obj.shape[0]), "cols": int(obj.shape[1])}
                    elif isinstance(obj, list):
                        texts.append(f"[$ {k} ] type=list len={len(obj)}")
                        info[k] = {"type": "list", "len": len(obj)}
                    elif isinstance(obj, dict):
                        texts.append(f"[$ {k} ] type=dict keys={list(obj.keys())[:20]}")
                        info[k] = {"type": "dict", "keys_preview": list(obj.keys())[:20]}
                    else:
                        s = str(obj)
                        texts.append(clamp(s, 2000))
                        info[k] = {"type": str(type(obj))}
                except Exception as e:
                    texts.append(f"[error processing {k}] {e}")
                    info[k] = {"error": str(e)}
            return clamp("\n".join(texts), max_chars), info
        except Exception as e:
            texts.append(f"[pyreadr read failed] {e}")

    # Fallback: lightweight rpy2 class-level introspection (no heavy slot dumping).
    try:
        import rpy2.robjects as ro  # type: ignore

        path_r = path.replace("\\", "/").replace("'", "\\'")
        ro.r(f"obj <- readRDS('{path_r}')")
        cls_vec = ro.r("class(obj)")
        cls = "|".join(str(x) for x in list(cls_vec))
        obj_len = int(ro.r("length(obj)")[0])
        texts.append(f"[rpy2] class={cls}")
        texts.append(f"[rpy2] length={obj_len}")
        return clamp("\n".join(texts), max_chars), {"parser": "rpy2", "class": cls, "length": obj_len}
    except Exception as e:
        return _rds_fallback(f"pyreadr/rpy2 parse failed: {e}")

def handle_fasta_fastq(bio_f, max_chars, sample_lines, seed, is_fastq=False) -> Tuple[str, dict]:
    raw = bio_f.read()
    decoded, enc = try_decodes(raw)
    lines = decoded.splitlines()
    picked = head_tail_random_lines(lines, want=sample_lines, seed=seed)
    # 简单统?
    seq_lens = []
    if is_fastq:
        for i in range(0, min(len(lines), 400), 4):
            if i+1 < len(lines):
                seq_lens.append(len(lines[i+1].strip()))
    else:
        cur = []
        for ln in lines[:1000]:
            if ln.startswith(">"):
                if cur:
                    seq_lens.append(len("".join(cur)))
                    cur = []
            else:
                cur.append(ln.strip())
        if cur:
            seq_lens.append(len("".join(cur)))
    stats = f"[encoding={enc}] entries≈{len(seq_lens)} len_mean≈{(sum(seq_lens)/len(seq_lens)):.1f}" if seq_lens else f"[encoding={enc}]"
    return clamp(stats + "\n" + "\n".join(picked), max_chars), {"encoding": enc, "entries_est": len(seq_lens), "parser": "fasta"}

def handle_vcf_bed_mtx(bio_f, max_chars, sample_lines, seed) -> Tuple[str, dict]:
    raw = bio_f.read()
    decoded, enc = try_decodes(raw)
    lines = decoded.splitlines()
    picked = head_tail_random_lines(lines, want=sample_lines, seed=seed)
    return clamp(f"[encoding={enc}] lines≈{len(lines)}\n" + "\n".join(picked), max_chars), {"encoding": enc, "total_lines": len(lines), "parser": "text-bio"}

def handle_zip(path: str, max_chars: int, sample_lines: int, seed: int) -> Tuple[str, dict]:
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            out = [f"[zip] entries={len(names)}", *names[:50]]
            # 尝试打开第一个文?like
            for nm in names:
                if nm.endswith(("/", "\\")):  # 目录
                    continue
                with z.open(nm) as f:
                    raw = f.read(4096)
                    text, enc = try_decodes(raw)
                    out.append(f"[preview:{nm} enc={enc}]")
                    out.append(clamp(text, 2000))
                    break
            return clamp("\n".join(out), max_chars), {"entries": len(names), "parser": "zip"}
    except Exception as e:
        return f"[zip open failed] {e}", {"error": str(e), "parser": "error"}

def handle_tar(path: str, max_chars: int, sample_lines: int, seed: int) -> Tuple[str, dict]:
    try:
        mode = "r:gz" if path.lower().endswith((".tgz",".tar.gz")) else "r"
        with tarfile.open(path, mode) as t:
            names = t.getnames()
            out = [f"[tar] entries={len(names)}", *names[:50]]
            for nm in names:
                try:
                    m = t.getmember(nm)
                    if m.isdir() or m.size == 0:
                        continue
                    f = t.extractfile(m)
                    if not f:
                        continue
                    raw = f.read(4096)
                    text, enc = try_decodes(raw)
                    out.append(f"[preview:{nm} enc={enc}]")
                    out.append(clamp(text, 2000))
                    break
                except Exception:
                    continue
            return clamp("\n".join(out), max_chars), {"entries": len(names), "parser": "tar"}
    except Exception as e:
        return f"[tar open failed] {e}", {"error": str(e), "parser": "error"}

def handle_binary(fp: str, max_chars: int) -> Tuple[str, dict]:
    with open(fp, "rb") as f:
        raw = f.read(1024)
    return clamp(ascii_hex_preview(raw, 512), max_chars), {"mode": "binary-hex-preview", "parser": "binary"}

def handle_npz(path: str, max_chars: int) -> Tuple[str, dict]:
    try:
        # 读取 .npz 文件
        npz_data = np.load(path)

        # 获取文件中的所有数组的键名
        text = [f"[npz] entries={len(npz_data.files)}"]
        for key in npz_data.files:
            text.append(f"Array: {key} - shape={npz_data[key].shape}, dtype={npz_data[key].dtype}")

        # 预览多个数组的数?
        preview_arrays = []
        for key in npz_data.files[:3]:  # 只预览前3个数?
            array_data = npz_data[key]
            array_preview = str(array_data[:5])  # 只显示前5个元?
            preview_arrays.append(f"[Preview of {key}] shape={array_data.shape}: {array_preview}")

        text.extend(preview_arrays)

        # 计算数值数组的统计信息
        stats = []
        for key in npz_data.files:
            array_data = npz_data[key]
            if np.issubdtype(array_data.dtype, np.number):  # 如果是数值类?
                stats.append(f"[Stats of {key}] mean={array_data.mean():.2f}, std={array_data.std():.2f}, min={array_data.min():.2f}, max={array_data.max():.2f}")

        text.extend(stats)

        # 如果数据是高维的，可以选择只展示前几维
        for key in npz_data.files:
            array_data = npz_data[key]
            if len(array_data.shape) > 2:  # 如果数组是多维的
                text.append(f"[High-dimensional preview of {key}] Shape: {array_data.shape}, Sample values:\n{array_data.flatten()[:20]}...")

        # 返回最终的文本信息并限制字符数
        def clean_shape(s):
            return tuple(int(x) for x in s) if s else None

        return clamp("\n".join(text), max_chars), {"entries": len(npz_data.files), "parser": "numpy", "shapes": {key: clean_shape(npz_data[key].shape) for key in npz_data.files}}

    except Exception as e:
        return f"[npz open failed] {e}", {"error": str(e), "parser": "error"}
def handle_ibd(path: str, max_chars: int) -> Tuple[str, dict]:
    """Handle .ibd with binary/size preview only."""
    try:
        # 打开 .ibd 文件并读取一些基本信?
        with open(path, "rb") as f:
            raw_data = f.read(1024)  # 读取文件的前 1024 字节来获取一些基础信息

        # 生成 ibd 文件的元数据
        file_size = os.path.getsize(path)
        size_human = human_size(file_size)
        preview = ascii_hex_preview(raw_data, max_len=512)

        text = [
            f"[ibd] file_size={file_size} bytes",
            f"[ibd] file_size_human={size_human}",
            f"[ibd] preview:\n{preview}"
        ]

        # 返回文本和元数据
        return clamp("\n".join(text), max_chars), {"parser": "ibd", "size_bytes": file_size, "size_human": size_human}
    except Exception as e:
        return f"[ibd read failed] {e}", {"error": str(e), "parser": "error"}

def handle_imzml(path: str, max_chars: int) -> Tuple[str, dict]:
    """Handle .imzML by reading key metadata from XML header."""
    import pyimzml
    try:
        # 读取 imzML 文件
        imzml_file = pyimzml.imzmlParser(path)

        # 获取基础信息
        text = [f"[imzML] shape={imzml_file.shape}"]

        # 获取质谱数据的预?
        preview_data = str(imzml_file[0][:5])  # 只显示前5个数据点
        text.append(f"[Preview of first data points]: {preview_data}")

        # 获取数据维度
        metadata = imzml_file.metadata
        text.append(f"[Metadata]: {json.dumps(metadata, indent=2)}")

        # 限制字符?
        return clamp("\n".join(text), max_chars), {"parser": "pyimzML", "shape": imzml_file.shape}

    except Exception as e:
        return f"[imzML open failed] {e}", {"error": str(e), "parser": "error"}

def handle_npy(path: str, max_chars: int) -> Tuple[str, dict]:
    import numpy as np
    """Handle .npy with shape/dtype preview."""
    try:
        # 读取 .npy 文件
        npy_data = np.load(path, allow_pickle=True)

        # 获取文件的基本信?
        text = [f"[npy] shape={npy_data.shape}, dtype={npy_data.dtype}"]

        # 预览数据
        preview_data = str(npy_data[:5])  # 只显示前5个元?
        text.append(f"[Preview of data]: {preview_data}")

        # 计算数值数组的统计信息（如果是数值类型）
        stats = []
        if np.issubdtype(npy_data.dtype, np.number):  # 如果数据类型为数值类?
            stats.append(f"[Stats] mean={npy_data.mean():.2f}, std={npy_data.std():.2f}, min={npy_data.min():.2f}, max={npy_data.max():.2f}")
        text.extend(stats)

        # 如果数据是高维的，选择只展示前几维
        if len(npy_data.shape) > 2:  # 如果数据是高维的
            text.append(f"[High-dimensional preview] Shape: {npy_data.shape}, Sample values:\n{npy_data.flatten()[:20]}...")

        # 返回最终的文本信息，并限制字符?
        def clean_shape(s):
            return tuple(int(x) for x in s) if s else None

        return clamp("\n".join(text), max_chars), {"entries": len(npy_data), "parser": "numpy", "shape": clean_shape(npy_data.shape)}

    except Exception as e:
        return f"[npy open failed] {str(e)}", {"error": str(e), "parser": "error"}

def handle_directory(path: str, max_chars: int, sample_lines: int, seed: int) -> Tuple[str, dict]:
    """处理文件夹：列出文件夹内的文件，并依次提取每个文件的 dataText"""
    if not os.path.isdir(path):
        return f"[directory] {path} is not a valid directory.", {"error": "not a directory", "parser": "error"}

    # 获取文件夹内的所有文件（包括子目录中的文件）
    file_list = []
    for root, dirs, files in os.walk(path):
        for file_name in files:
            file_path = os.path.join(root, file_name)
            # 这里可以选择限制文件类型，如只处理特定扩展名的文?
            #if file_name.lower().endswith((".txt", ".csv", ".tsv", ".npy", ".npz", ".h5ad", ".rds", ".json", ".xlsx", ".xls", ".parquet", ".feather", ".gz")):
            file_list.append(file_path)

    if not file_list:
        return "[directory] No recognized files found in the directory.", {"error": "no files found", "parser": "directory"}

    # 对文件夹内的每个文件提取数据文本
    all_file_data = []
    for file in file_list:
        try:
            out = generate_data_text(file, max_chars, sample_lines, seed)
            all_file_data.append({
                "file_name": os.path.basename(file),
                "dataText": out["dataText"],
                "meta": out["meta"]
            })
        except Exception as e:
            all_file_data.append({
                "file_name": os.path.basename(file),
                "error": str(e)
            })

    # 最终返回文件夹内的文件数据
    return json.dumps(all_file_data, ensure_ascii=False, indent=2), {"parser":"directory","total_files": len(file_list)}

# ---------- 入口分发 ----------

def generate_data_text(path: str, max_chars: int, sample_lines: int, seed: int):
    p = Path(path)
    if p.is_dir():
        text, meta = handle_directory(p, max_chars, sample_lines, seed)
        handler = "directory"
        return {
        "file_name": p.name,
        "suffix": 'directory',
        "handler": handler,
        "dataText": clamp(text, max_chars),
        "warnings": [],
        "meta": meta,
        }
    else:
        suffix = "".join(p.suffixes).lower()  # 处理 .tar.gz 之类
        base_suf = p.suffix.lower()
        size = os.path.getsize(path)

    # 压缩/容器优先
    if p.is_dir():
        text, meta = handle_directory(path, max_chars, sample_lines, seed)
        handler = "directory"
    elif suffix.endswith((".tar.gz",".tgz",".tar")):
        text, meta = handle_tar(path, max_chars, sample_lines, seed)
        handler = "tar"
    elif suffix.endswith(".ibd"):
        text, meta = handle_ibd(path, max_chars)
        handler = "ibd"
    elif suffix.endswith(".imzml"):
        text, meta = handle_imzml(path, max_chars)
        handler = "imzml"
    elif base_suf == ".zip":
        text, meta = handle_zip(path, max_chars, sample_lines, seed)
        handler = "zip"
    elif base_suf == ".npz":
        text, meta = handle_npz(path, max_chars)
        handler = "npz"
    elif base_suf == ".npy":
        text, meta = handle_npy(path, max_chars)
        handler = "npy"
    elif base_suf in (".h5ad",):
        text, meta = handle_h5ad(path, max_chars)
        handler = "h5ad"
    elif base_suf in (".h5", ".hdf5"):
        text, meta = handle_hdf5(path, max_chars)
        handler = "hdf5"
    elif base_suf == ".rds":
        text, meta = handle_rds(path, max_chars)
        handler = "rds"
    elif base_suf in (".parquet", ".feather"):
        text, meta = handle_parquet_feather(path, max_chars)
        handler = base_suf.strip(".")
    elif base_suf in (".xlsx", ".xls"):
        text, meta = handle_excel(path, max_chars)
        handler = "excel"
    else:
        # 可能??压文本流
        bio_f, comp = open_maybe_compressed(path)
        try:
            if base_suf in (".csv", ".tsv"):
                text, meta = handle_csv_tsv(bio_f, max_chars, sample_lines, seed, sep_hint=("\t" if base_suf==".tsv" else None))
                handler = base_suf.strip(".") + (f"+{comp}" if comp!="none" else "")
            elif base_suf in (".json", ".ndjson"):
                text, meta = handle_json(bio_f, max_chars, sample_lines, seed)
                handler = "json" + (f"+{comp}" if comp!="none" else "")
            elif base_suf in (".txt", ".log", ".md", ".yaml", ".yml", ".ini", ".cfg"):
                text, meta = handle_plain_text(bio_f, max_chars, sample_lines, seed)
                handler = "text" + (f"+{comp}" if comp!="none" else "")
            elif base_suf in (".fa", ".fasta"):
                text, meta = handle_fasta_fastq(bio_f, max_chars, sample_lines, seed, is_fastq=False)
                handler = "fasta" + (f"+{comp}" if comp!="none" else "")
            elif base_suf in (".fq", ".fastq"):
                text, meta = handle_fasta_fastq(bio_f, max_chars, sample_lines, seed, is_fastq=True)
                handler = "fastq" + (f"+{comp}" if comp!="none" else "")
            elif base_suf in (".vcf", ".bed", ".mtx"):
                text, meta = handle_vcf_bed_mtx(bio_f, max_chars, sample_lines, seed)
                handler = base_suf.strip(".") + (f"+{comp}" if comp!="none" else "")
            elif base_suf in (".gz", ".bz2", ".xz", ".lzma"):
                # 压缩但未知内部类型：做文本尝试，否则二进?
                raw = bio_f.read(4096)
                bio_f.close()
                s, enc = try_decodes(raw)
                if re.search(r"[\n\r]", s):
                    text = f"[compressed-unknown as text enc={enc}]\n" + clamp(s, max_chars)
                    meta = {"encoding": enc}
                    handler = f"compressed-{base_suf.strip('.')}-text"
                else:
                    text = ascii_hex_preview(raw, 512)
                    meta = {"note": "no newline detected; showing hex preview"}
                    handler = f"compressed-{base_suf.strip('.')}-binary"
            else:
                # 尝试作为文本；不行就二进制预?
                bio_f.seek(0)
                raw = bio_f.read(4096)
                s, enc = try_decodes(raw)
                if re.search(r"[\n\r\t]", s):  # 有明显文本痕?
                    bio_f.seek(0)
                    text, meta = handle_plain_text(bio_f, max_chars, sample_lines, seed)
                    handler = "text-heuristic"
                else:
                    text = ascii_hex_preview(raw, 512)
                    meta = {"note": "binary-like; showing hex/ascii preview"}
                    handler = "binary-heuristic"
        finally:
            try:
                bio_f.close()
            except Exception:
                pass

    return {
        "file_name": p.name,
        "suffix": base_suf or p.suffix.lower(),
        "size_bytes": os.path.getsize(path),
        "size_human": human_size(size),
        "handler": handler,
        "dataText": clamp(text, max_chars),
        "warnings": [],
        "meta": meta,
    }

# ---------- CLI ----------

def parse_args(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Extract representative text (dataText) from data files for AI inspection.")
    ap.add_argument("path", help="Path to the input file")
    ap.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="Max characters for dataText")
    ap.add_argument("--sample-lines", type=int, default=DEFAULT_SAMPLE_LINES, help="Max sampled lines for text-ish formats")
    ap.add_argument("--seed", type=int, default=RANDOM_SEED, help="Random seed for mid-sampling")
    ap.add_argument("--pretty", action="store_true", help="Pretty JSON output")
    return ap.parse_args(argv)

def main():
    args = parse_args()
    path = args.path
    if not os.path.exists(path):
        print(json.dumps({"error": f"not a file or directory: {path}"}))
        sys.exit(1)
    try:
        out = generate_data_text(path, args.max_chars, args.sample_lines, args.seed)
        js = json.dumps(out, ensure_ascii=False, indent=2 if args.pretty else None)
        print(js)
    except Exception as e:
        print(json.dumps({"error": str(e)}))
        sys.exit(2)

if __name__ == "__main__":
    main()








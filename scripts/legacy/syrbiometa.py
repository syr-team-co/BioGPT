import os
import re
import csv
import json
import random
import chardet
import pandas as pd

def detect_encoding(file_path):
    with open(file_path, 'rb') as f:
        return chardet.detect(f.read())['encoding']

def _safe_head_df(df: pd.DataFrame, n=5):
    """保证拿到一个小样本，且列为字符串，便于下游展示。"""
    if df is None:
        return None
    df = df.copy()
    df.columns = [str(c) for c in df.columns]
    return df.head(n)

def _add_basic(datasource, file_path, file_extension, encoding='binary'):
    datasource.append({'info_type': 'file_name', 'metadata': os.path.basename(file_path)})
    datasource.append({'info_type': 'file_extension', 'metadata': file_extension})
    try:
        file_size = os.path.getsize(file_path)
    except Exception:
        file_size = -1
    datasource.append({'info_type': 'file_size', 'metadata': file_size})
    datasource.append({'info_type': 'encoding_type', 'metadata': encoding})

def syrbiometa(file_path):
    datasource = []
    ext = os.path.splitext(file_path)[1].lower()

    try:
        # ---------- CSV ----------
        if ext == '.csv':
            enc = detect_encoding(file_path) or 'utf-8'
            _add_basic(datasource, file_path, ext, enc)
            # 只读前几行，减少开销
            df = pd.read_csv(file_path, encoding=enc, nrows=5)
            df_sample = _safe_head_df(df, 5)

            header = list(df_sample.columns)
            datasource.append({'info_type': 'column_number', 'metadata': len(header)})
            datasource.append({'info_type': 'colnames_example', 'metadata': ' '.join(header[:5])})
            datasource.append({'info_type': 'structured_data', 'metadata': 'yes'})

            if not df_sample.empty:
                num_cols = len(header)
                idxs = sorted(random.sample(range(num_cols), min(5, num_cols)))
                row0 = df_sample.iloc[0]
                row_rand = ' '.join(f"{header[i]}: {row0.iloc[i]}" for i in idxs)
                datasource.append({'info_type': 'randomzied_column_show', 'metadata': row_rand})
                # 行名/索引示例
                if df_sample.index.name or not isinstance(df_sample.index, pd.RangeIndex):
                    idx_vals = [str(x) for x in df_sample.index[:5]]
                    datasource.append({'info_type': 'rownames_example', 'metadata': ' '.join(idx_vals)})
                    datasource.append({'info_type': 'rownames_ordered', 'metadata': 'yes' if df_sample.index.is_monotonic_increasing else 'no'})
                else:
                    datasource.append({'info_type': 'rownames_ordered', 'metadata': 'unknown'})

            datasource.append({'info_type': 'suggested_reading_method', 'metadata': "pd.read_csv('file.csv')"})

        # ---------- TXT ----------
        elif ext == '.txt':
            enc = detect_encoding(file_path) or 'utf-8'
            _add_basic(datasource, file_path, ext, enc)

            # 尝试分隔符：\t, 逗号, 空白
            tried = [
                {'sep': '\t', 'label': r'\t'},
                {'sep': ',',  'label': ','},
                {'sep': r'\s+', 'label': r'\s+'}
            ]
            df_sample = None
            used_label = None
            for t in tried:
                try:
                    df_sample = pd.read_csv(file_path, sep=t['sep'], engine='python', encoding=enc, nrows=5)
                    used_label = t['label']
                    break
                except Exception:
                    continue
            if df_sample is None:
                raise ValueError("Cannot detect delimiter for TXT.")

            df_sample = _safe_head_df(df_sample, 5)
            header = list(df_sample.columns)
            datasource.append({'info_type': 'column_number', 'metadata': len(header)})
            datasource.append({'info_type': 'colnames_example', 'metadata': ' '.join(header[:5])})
            datasource.append({'info_type': 'structured_data', 'metadata': 'yes'})

            if not df_sample.empty and len(header) > 0:
                num_cols = len(header)
                idxs = sorted(random.sample(range(num_cols), min(5, num_cols)))
                row0 = df_sample.iloc[0]
                row_rand = ' '.join(f"{header[i]}: {row0.iloc[i]}" for i in idxs)
                datasource.append({'info_type': 'randomzied_column_show', 'metadata': row_rand})
                if df_sample.index.name or not isinstance(df_sample.index, pd.RangeIndex):
                    idx_vals = [str(x) for x in df_sample.index[:5]]
                    datasource.append({'info_type': 'rownames_example', 'metadata': ' '.join(idx_vals)})
                    datasource.append({'info_type': 'rownames_ordered', 'metadata': 'yes' if df_sample.index.is_monotonic_increasing else 'no'})
                else:
                    datasource.append({'info_type': 'rownames_ordered', 'metadata': 'unknown'})

            datasource.append({'info_type': 'suggested_reading_method', 'metadata': f"pd.read_csv('file.txt', sep='{used_label}')"})

        # ---------- XLSX/XLS ----------
        elif ext in ['.xlsx', '.xls']:
            _add_basic(datasource, file_path, ext, 'binary')
            engine = 'openpyxl' if ext == '.xlsx' else None
            try:
                xls = pd.ExcelFile(file_path, engine=engine)
                sheet_names = xls.sheet_names
                datasource.append({'info_type': 'sheet_names', 'metadata': ', '.join(sheet_names)})
                datasource.append({'info_type': 'sheet_count', 'metadata': len(sheet_names)})
                df = pd.read_excel(xls, sheet_name=sheet_names[0], engine=engine, nrows=5)
            except Exception:
                df = pd.read_excel(file_path, nrows=5)

            df_sample = _safe_head_df(df, 5)
            header = list(df_sample.columns)
            datasource.append({'info_type': 'column_number', 'metadata': len(header)})
            datasource.append({'info_type': 'colnames_example', 'metadata': ' '.join(header[:5])})
            datasource.append({'info_type': 'structured_data', 'metadata': 'yes'})

            if not df_sample.empty and len(header) > 0:
                num_cols = len(header)
                idxs = sorted(random.sample(range(num_cols), min(5, num_cols)))
                row0 = df_sample.iloc[0]
                row_rand = ' '.join(f"{header[i]}: {row0.iloc[i]}" for i in idxs)
                datasource.append({'info_type': 'randomzied_column_show', 'metadata': row_rand})

            datasource.append({'info_type': 'suggested_reading_method', 'metadata': "pd.read_excel('file.xlsx')"})

        # ---------- RDS ----------
        elif ext == '.rds':
            _add_basic(datasource, file_path, ext, 'binary')
            import pyreadr
            result = pyreadr.read_r(file_path)   # 单对象，key 为 None
            obj = result[None] if None in result else list(result.values())[0]

            if isinstance(obj, pd.DataFrame):
                df_sample = _safe_head_df(obj, 5)
                header = list(df_sample.columns)
                datasource.append({'info_type': 'column_number', 'metadata': len(header)})
                datasource.append({'info_type': 'colnames_example', 'metadata': ' '.join(header[:5])})
                datasource.append({'info_type': 'structured_data', 'metadata': 'yes'})
                if not df_sample.empty:
                    num_cols = len(header)
                    idxs = sorted(random.sample(range(num_cols), min(5, num_cols)))
                    row0 = df_sample.iloc[0]
                    row_rand = ' '.join(f"{header[i]}: {row0.iloc[i]}" for i in idxs)
                    datasource.append({'info_type': 'randomzied_column_show', 'metadata': row_rand})
                datasource.append({'info_type': 'suggested_reading_method', 'metadata': "pyreadr.read_r('file.rds')"})
            else:
                # 非 DataFrame：给出对象类型和（若是 dict）前几个键
                datasource.append({'info_type': 'structured_data', 'metadata': 'no'})
                datasource.append({'info_type': 'object_type', 'metadata': type(obj).__name__})
                if isinstance(obj, dict):
                    keys = list(obj.keys())[:5]
                    datasource.append({'info_type': 'object_keys_example', 'metadata': ', '.join(map(str, keys))})
                datasource.append({'info_type': 'suggested_reading_method', 'metadata': "pyreadr.read_r('file.rds')"})

        # ---------- H5AD / H5 ----------
        elif ext in ['.h5ad', '.h5']:
            _add_basic(datasource, file_path, ext, 'binary')
            import scanpy as sc

            if ext == '.h5ad':
                adata = sc.read_h5ad(file_path)  # 如数据很大，可考虑 backed='r'
                datasource.append({'info_type': 'suggested_reading_method', 'metadata': "scanpy.read_h5ad('file.h5ad')"})
            else:
                # 如果你的 .h5 确定是 10x 格式
                try:
                    adata = sc.read_10x_h5(file_path)
                    datasource.append({'info_type': 'suggested_reading_method', 'metadata': "scanpy.read_10x_h5('file.h5')"})
                except Exception:
                    # 退而求其次尝试当 h5ad 读（视你的数据而定）
                    adata = sc.read_h5ad(file_path)
                    datasource.append({'info_type': 'suggested_reading_method', 'metadata': "scanpy.read_h5ad('file.h5')"})
            # 结构信息
            datasource.append({'info_type': 'structured_data', 'metadata': 'yes'})
            datasource.append({'info_type': 'row_count', 'metadata': int(adata.n_obs)})        # cells
            datasource.append({'info_type': 'column_number', 'metadata': int(adata.n_vars)})   # genes

            # 示例名
            if adata.n_obs > 0:
                datasource.append({'info_type': 'obs_names_example', 'metadata': ' '.join(map(str, adata.obs_names[:5]))})
            if adata.n_vars > 0:
                datasource.append({'info_type': 'var_names_example', 'metadata': ' '.join(map(str, adata.var_names[:5]))})

            # 注释列（有助于 AI 生成分析代码）
            if adata.obs.shape[1] > 0:
                datasource.append({'info_type': 'obs_columns', 'metadata': ', '.join(map(str, list(adata.obs.columns)[:20]))})
            if adata.var.shape[1] > 0:
                datasource.append({'info_type': 'var_columns', 'metadata': ', '.join(map(str, list(adata.var.columns)[:20]))})

        else:
            raise ValueError(f"Unsupported file type: {ext}")

    except Exception as e:
        datasource.append({'info_type': 'error', 'metadata': str(e)})

    return datasource

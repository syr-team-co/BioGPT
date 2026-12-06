from datetime import datetime, timedelta
import pandas as pd
import requests
import os
import json
import openai
# from langchain_community.prompts import PromptTemplate
# from langchain_community.llms import OpenAI
# from langchain_community.chains import LLMChain
import matplotlib.pyplot as plt
import ast
import shutil
from flask import Flask, jsonify, request, send_file
import os
import shutil
import tempfile
from typing import Optional

from pydantic import ValidationError


# # 模拟生成 modelOutput
# def generate_model_output_demo(user_input):
#     # 这里你可以用你自己的逻辑来生成 modelOutput
#     # return f"Simulated response for: {user_input}"
#     # 调用内部接口api2
#     s="http://localhost:5000/api/chat/generate_response?message="+str(user_input)
#     response = requests.get(s)  # 指定接口的URL
#     if response.status_code == 200:
#         return "API_GPT:" + response.text
#     else:
#         return "API_GPT: Failed to call API2!"

def secure_filename(filename):
    """
    确保文件名安全，不包含不合法字符。
    """
    return filename


# 处理 XLSX 文件并返回前5行示例数据
def process_xlsx(file_path):
    """Read an Excel file and return the first five rows as a list of dicts."""
    engine = 'openpyxl' if file_path.lower().endswith('.xlsx') else None
    try:
        xls = pd.ExcelFile(file_path, engine=engine)
        df = pd.read_excel(xls, sheet_name=xls.sheet_names[0], engine=engine)
    except Exception:
        # fallback to the default reader if the above fails
        df = pd.read_excel(file_path)

    result = df.head(5).to_dict(orient='records')
    return result



def traverse_directory(root_path):
    """
    遍历目录，记录每个文件和文件夹的名称、路径和是否为文件，并递归地处理其子文件或文件夹。

    :param root_path: 起始目录路径
    :return: 一个列表，其中包含所有文件和文件夹的详细信息
    """

    def traverse(path):
        dir_list = []
        entries = sorted(
            os.scandir(path),
            key=lambda item: (item.is_file(), item.name.lower()),
        )
        for entry in entries:
            normalized_path = entry.path.replace('\\', '/')
            entry_info = {
                'name': entry.name,
                # 'path': entry.path[:entry.path.rfind("/")],
                'path': normalized_path,
                'isFile': entry.is_file(),
                'dirList': []
            }
            if entry.is_dir():
                # 递归处理子目录，并将结果存储到 'dirList'
                entry_info['path'] = normalized_path
                entry_info['dirList'] = traverse(entry.path)
            dir_list.append(entry_info)
        return dir_list

    return list(traverse(root_path))

def delete_recursive(path):
    """
    递归删除指定路径及其所有内容。
    """
    """删除指定的文件或目录路径。

    Args:
        path (str): 要删除的文件或目录的路径。
    """
    # 检查路径是否存在
    if os.path.exists(path):
        # 如果是文件，则直接删除
        if os.path.isfile(path):
            os.remove(path)
        # 如果是目录，则递归删除目录及其内容
        elif os.path.isdir(path):
            shutil.rmtree(path)
        print(f"Successfully deleted: {path}")
    else:
        print(f"Path does not exist: {path}")

def final_data(code,msg,data):
    return {"code":code,"msg":msg,"data":data}


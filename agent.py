#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
极简命令行 Agent（持续执行版）
配置在下面，直接 python agent.py 运行。
模型把要执行的命令放在 <task>...</task> 里，脚本自动执行并把结果回传，
模型可继续输出新的 <task>，直到不再输出或达到最大轮数。

用法:
    python agent.py               # 正常启动对话
    python agent.py --list-models # 列出远端所有可用模型
    python agent.py -h            # 查看帮助
"""

import argparse
import os
import re
import sys
import json
import subprocess
import urllib.request
import urllib.error

IS_WINDOWS = (os.name == "nt")
if IS_WINDOWS:
    # Windows 控制台/重定向默认用本地编码（GBK 等），统一切到 UTF-8，避免中文和 emoji 输出报错
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

# ==================== 配置区（改这里） ====================
API_URL = "https://******/v1/chat/completions"  # 大模型接口地址
API_KEY = "sk-******"                  # 你的 key
MODEL   = "gpt-6.2-astra"                                # 模型名

SHELL_TIMEOUT = 30      # 单条命令超时秒数
MAX_AGENT_LOOPS = 10    # 单轮用户输入内，最多连续执行多少轮 task
# =========================================================

SYSTEM_PROMPT = """你是一个命令行 Agent，运行在用户的终端里。
你可以和用户多轮对话，并且可以持续执行命令来完成目标。

规则：
1. 所有需要执行的 shell 命令，必须放在 <task> 和 </task> 之间，例如：
<task>ls -la</task>
2. 一次可以放多个 <task>，我会按顺序执行，并把每条命令的输出回传给你。
3. 收到执行结果后，你可以继续输出新的 <task> 来推进任务，直到完成或需要询问用户。
4. 不要编造命令执行结果。不需要执行命令时，直接正常回答，不要输出 <task>。
5. 命令在用户当前 shell 环境中执行（{os_name}），注意幂等和安全。""".format(
    os_name="Windows cmd/PowerShell" if IS_WINDOWS else "Linux/macOS shell"
)

# 对话历史
messages = [{"role": "system", "content": SYSTEM_PROMPT}]


def call_llm(messages):
    """调用大模型，返回 assistant 文本。"""
    if not API_KEY or API_KEY.startswith("sk-xxx"):
        raise RuntimeError("请先在文件开头配置 API_KEY")

    payload = {
        "model": MODEL,
        "messages": messages,
        "temperature": 0.2,
        "stream": False,
    }
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            obj = json.loads(resp.read().decode("utf-8"))
            return obj["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')[:500]}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误: {e.reason}")


def list_models():
    """GET {API_URL 的服务器根}/v1/models，打印远端所有模型。"""
    # API_URL 形如 https://host[:port]/v1/chat/completions -> https://host[:port]/v1/models
    root = API_URL.rsplit("/chat/completions", 1)[0]
    models_url = root + "/models"
    req = urllib.request.Request(
        models_url,
        headers={"Authorization": f"Bearer {API_KEY}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            obj = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')[:500]}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误: {e.reason}")

    data = obj.get("data") or []
    if not data:
        print("(服务器没有返回任何模型)")
        return
    print(f"远端可用模型（共 {len(data)} 个）:")
    for item in data:
        mid = item.get("id") or item.get("name") or "?"
        owner = item.get("owned_by", "")
        suffix = f"  [{owner}]" if owner else ""
        print(f"  - {mid}{suffix}")
    print(f"\n当前使用: {MODEL}（修改文件头 MODEL 或对应配置）")


TASK_RE = re.compile(r"<task>(.*?)</task>", re.DOTALL)


def extract_tasks(text):
    """提取所有 <task>...</task> 中的命令，返回列表。"""
    return [m.strip() for m in TASK_RE.findall(text) if m.strip()]


def run_shell(cmd):
    """执行命令，返回 (exit_code, 合并输出)。"""
    try:
        r = subprocess.run(
            cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=SHELL_TIMEOUT,
            encoding="utf-8",
            errors="replace",
        )
        out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
        out = out.strip() or "(无输出)"
        return r.returncode, out
    except subprocess.TimeoutExpired:
        return -1, f"[超时] 命令执行超过 {SHELL_TIMEOUT} 秒"
    except Exception as e:
        return -1, f"[执行失败] {e}"


def agent_loop(user_text):
    """
    一轮用户输入，可能触发多轮 task 执行。
    持续：模型输出 task -> 执行 -> 回传结果 -> 模型继续输出 task ...
    直到模型不再输出 task，或达到 MAX_AGENT_LOOPS。
    """
    messages.append({"role": "user", "content": user_text})

    for loop in range(MAX_AGENT_LOOPS):
        reply = call_llm(messages)
        messages.append({"role": "assistant", "content": reply})
        print(f"\n🤖 Agent{' (第%d轮)' % (loop + 1) if loop > 0 else ''}:\n{reply}")

        tasks = extract_tasks(reply)
        if not tasks:
            return  # 没有 task，本轮结束

        # 依次执行所有 task，把结果打包回传给模型
        results = []
        for cmd in tasks:
            print(f"\n⚙️  执行: {cmd}")
            code, out = run_shell(cmd)
            print(f"📤 [{code}] {out}")
            results.append(f"<result>\n命令: {cmd}\n退出码: {code}\n输出:\n{out}\n</result>")

        messages.append({
            "role": "user",
            "content": "以下是命令执行结果，请继续推进任务（如需要可继续输出 <task>）：\n" + "\n".join(results),
        })

    print(f"\n⚠️  达到最大连续执行轮数 {MAX_AGENT_LOOPS}，本轮结束。")


def main():
    global MODEL, SHELL_TIMEOUT, MAX_AGENT_LOOPS
    parser = argparse.ArgumentParser(
        description="极简命令行 Agent：与远端大模型多轮对话，模型用 <task> 标签驱动命令执行。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例:\n"
               "  python agent.py                正常启动对话\n"
               "  python agent.py --list-models  列出远端所有可用模型\n"
               "  python agent.py --model gpt-4o 指定模型启动对话\n"
               "  python agent.py --timeout 60   单条命令超时改为 60 秒\n",
    )
    parser.add_argument("-m", "--model", metavar="NAME",
                        help=f"覆盖文件头 MODEL 配置（当前: {MODEL}）")
    parser.add_argument("--list-models", action="store_true",
                        help="列出远端所有可用模型后退出")
    parser.add_argument("-t", "--timeout", type=int, metavar="SEC", default=SHELL_TIMEOUT,
                        help=f"单条命令超时秒数（默认: {SHELL_TIMEOUT}）")
    parser.add_argument("--max-loops", type=int, metavar="N", default=MAX_AGENT_LOOPS,
                        help=f"单轮输入内最多连续执行多少轮 task（默认: {MAX_AGENT_LOOPS}）")
    args = parser.parse_args()

    if args.model:
        MODEL = args.model
    if args.timeout:
        SHELL_TIMEOUT = args.timeout
    if args.max_loops:
        MAX_AGENT_LOOPS = args.max_loops

    if args.list_models:
        try:
            list_models()
        except Exception as e:
            print(f"❌ 出错: {e}", file=sys.stderr)
            sys.exit(1)
        return

    print("💬 命令行 Agent 已启动（持续执行模式）。输入 exit/quit 退出。")
    print(f"   模型: {MODEL}  命令超时: {SHELL_TIMEOUT}s  最大轮数: {MAX_AGENT_LOOPS}\n")
    while True:
        try:
            user = input(">> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye.")
            break
        if not user:
            continue
        if user.lower() in ("exit", "quit", ":q"):
            print("bye.")
            break
        try:
            agent_loop(user)
        except Exception as e:
            print(f"\n❌ 出错: {e}\n")


if __name__ == "__main__":
    main()

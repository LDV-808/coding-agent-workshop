import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx


def get_secret():
    return "Key lime pie"


def read_file(path):
    try:
        return Path(path).read_text()
    except FileNotFoundError:
        return f"Error: file not found: {path}"
    except OSError as error:
        return f"Error reading {path}: {error}"


def list_files(path):
    try:
        directory = Path(path)
        if not directory.is_dir():
            return f"Error: directory not found: {path}"
        return "\n".join(str(file) for file in sorted(directory.rglob("*")) if file.is_file())
    except OSError as error:
        return f"Error listing {path}: {error}"


def edit_file(path, old, new):
    file_path = Path(path)
    try:
        if not file_path.exists():
            if old == "":
                file_path.write_text(new)
                return "OK"
            return f"Error: '{old}' text not found in {path}"

        contents = file_path.read_text()
        if old == "":
            return f"Error: old text is empty in existing file {path}"

        occurrences = contents.count(old)
        if occurrences == 0:
            return f"Error: '{old}' text not found in {path}"
        if occurrences > 1:
            return f"Error: '{old}' text occurs more than once in {path}"

        file_path.write_text(contents.replace(old, new, 1))
        return "OK"
    except (OSError, UnicodeError) as error:
        return f"Error editing {path}: {error}"


def run_command(command):
    try:
        approval = input(f'Run "{command}"? [y/N] ')
    except EOFError:
        approval = ""

    if approval != "y":
        return "The user declined to run this command."

    try:
        completed = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return (
            f"Exit code: {completed.returncode}\n"
            f"STDOUT:\n{completed.stdout}\n"
            f"STDERR:\n{completed.stderr}"
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout or ""
        stderr = error.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode(errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        return f"Error: command timed out after 30 seconds\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"
    except OSError as error:
        return f"Error running command: {error}"


def main():
    debug = "--debug" in sys.argv[1:]
    arguments = [argument for argument in sys.argv[1:] if argument != "--debug"]
    one_shot_prompt = arguments[-1] if arguments else None
    one_shot_mode = one_shot_prompt is not None
    one_shot_failed = False
    trace_lines = []
    request_count = 0

    def trace_line(line):
        if debug:
            print(line)
            trace_lines.append(line)

    def trace_message(message):
        if not debug:
            return

        role = message["role"]
        if message.get("tool_calls"):
            calls = []
            for call in message["tool_calls"]:
                function = call["function"]
                calls.append(f'{function["name"]}({function["arguments"]}) id={call["id"]}')
            content = "tool_calls: " + ", ".join(calls)
        elif role == "tool":
            content = f'{message["tool_call_id"]} -> {message["content"]!r}'
        else:
            content = str(message.get("content") or "").replace("\n", "\\n")

        trace_line(f"[{len(messages)}] {role:<10} {content}")

    endpoint = os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/")
    api_key = os.environ["AZURE_OPENAI_API_KEY"]
    deployment = os.environ["AZURE_OPENAI_DEPLOYMENT"]
    system_prompt = Path(__file__).with_name("system_prompt.md").read_text()
    messages = [{"role": "system", "content": system_prompt}]
    trace_message(messages[0])

    while True:
        if one_shot_mode:
            user_input = one_shot_prompt
            one_shot_prompt = None
        else:
            try:
                user_input = input("> ")
            except EOFError:
                break

        if user_input == "exit":
            break

        user_message = {"role": "user", "content": user_input}
        messages.append(user_message)
        trace_message(user_message)
        body = {
            "model": deployment,
            "reasoning_effort": "none",
            "messages": messages,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "get_secret",
                        "description": "Gets the magical secret value",
                        "parameters": {"type": "object", "properties": {}},
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "description": "Reads the contents of a file at the given path",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string", "description": "Path to the file to read"}
                            },
                            "required": ["path"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "list_files",
                        "description": "Lists file paths under the given directory recursively, but does not return their contents",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string", "description": "Directory path to list"}
                            },
                            "required": ["path"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "edit_file",
                        "description": "Replaces one unique text fragment in a file. If the file is missing and old is empty, creates it. Returns an error if old is missing or repeated.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string", "description": "File path"},
                                "old": {"type": "string", "description": "Exact text to replace"},
                                "new": {"type": "string", "description": "Replacement text"},
                            },
                            "required": ["path", "old", "new"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "run_command",
                        "description": "Asks for confirmation before running a shell command, then returns stdout, stderr, and exit code. Commands time out after 30 seconds.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "command": {"type": "string", "description": "Shell command to run"}
                            },
                            "required": ["command"],
                        },
                    },
                },
            ],
        }
        headers = {"api-key": api_key}

        for tool_round in range(10):
            response = None
            for attempt in range(2):
                try:
                    request_count += 1
                    response = httpx.post(
                        f"{endpoint}/openai/v1/chat/completions",
                        headers=headers,
                        json=body,
                        timeout=120,
                    )
                    usage = response.json().get("usage", {})
                    trace_line(
                        f"    (request {request_count}: {usage.get('prompt_tokens', '?')} prompt tokens, "
                        f"{usage.get('completion_tokens', '?')} completion tokens)"
                    )
                    if response.status_code == 429 and attempt == 0:
                        print("The service is busy; retrying in 10 seconds.")
                        time.sleep(10)
                        continue

                    if response.status_code != 200:
                        error = response.json().get("error", {}).get("message", "Unknown API error")
                        raise RuntimeError(f"API error: {error}")

                    break
                except httpx.TimeoutException:
                    trace_line(f"    (request {request_count}: timed out; token usage unavailable)")
                    if attempt == 0:
                        print("The request timed out; retrying in 10 seconds.")
                        time.sleep(10)
                    else:
                        print("The request timed out again; try another message later.")
                        if one_shot_mode:
                            one_shot_failed = True
                except RuntimeError as error:
                    print(error)
                    if one_shot_mode:
                        one_shot_failed = True
                    break

            if response is None or response.status_code != 200:
                break

            assistant_message = response.json()["choices"][0]["message"]
            tool_calls = assistant_message.get("tool_calls")
            if tool_calls:
                messages.append(assistant_message)
                trace_message(assistant_message)
                for tool_call in tool_calls:
                    tool_name = tool_call["function"]["name"]
                    try:
                        if tool_name == "get_secret":
                            result = get_secret()
                        elif tool_name == "read_file":
                            arguments = json.loads(tool_call["function"]["arguments"])
                            result = read_file(arguments["path"])
                        elif tool_name == "list_files":
                            arguments = json.loads(tool_call["function"]["arguments"])
                            result = list_files(arguments["path"])
                        elif tool_name == "edit_file":
                            arguments = json.loads(tool_call["function"]["arguments"])
                            result = edit_file(arguments["path"], arguments["old"], arguments["new"])
                        elif tool_name == "run_command":
                            arguments = json.loads(tool_call["function"]["arguments"])
                            result = run_command(arguments["command"])
                        else:
                            result = f"Error: unknown tool {tool_name}"
                    except (json.JSONDecodeError, KeyError, TypeError) as error:
                        result = f"Error: {error}"

                    tool_message = {
                        "role": "tool",
                        "tool_call_id": tool_call["id"],
                        "content": result,
                    }
                    messages.append(tool_message)
                    trace_message(tool_message)
                continue

            print(assistant_message.get("content"))
            messages.append(assistant_message)
            trace_message(assistant_message)
            break
        else:
            print("Tool loop reached its 10-round limit.")

        if one_shot_mode:
            break

    if debug:
        Path(__file__).with_name("trace.txt").write_text("\n".join(trace_lines) + "\n")
    if one_shot_failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import time
from collections.abc import Sequence

from . import VERSION, JsonObject, JsonValue, LoginRequired, McpError
from .auth import logout, read_credentials
from .config import (
    PROJECT_CONFIG,
    LocalServer,
    Server,
    add_local_server,
    add_server,
    config_path,
    get_server,
    load_config,
    load_project_config,
    project_dir,
    remove_server,
)
from .local import LocalSession, display_path, format_status, running, stop
from .login import login
from .protocol import Session, call_tool, find_tool, list_tools
from .render import format_result, format_tool, format_tools
from .stdio import launch
from .text import (
    PLAIN,
    Role,
    Style,
    dump_json,
    one_line,
    sanitize_text,
    terminal_columns,
    terminal_style,
    write_diagnostic,
    write_output,
)
from .transport import HEADER_NAME


def parse_header(value: str) -> tuple[str, str]:
    name, separator, content = value.partition(":")
    if not separator or not HEADER_NAME.fullmatch(name.strip()):
        raise argparse.ArgumentTypeError(f"expected 'Name: value', got {value!r}")
    return name.strip(), content.strip()


def parse_env(value: str) -> tuple[str, str]:
    name, separator, content = value.partition("=")
    if not separator or not name:
        raise argparse.ArgumentTypeError(f"expected 'NAME=value', got {value!r}")
    return name, content


def open_session(server: Server | LocalServer) -> Session | LocalSession:
    return LocalSession(server) if isinstance(server, LocalServer) else Session(server)


def count_tools(server: Server | LocalServer) -> int:
    """List the server's tools once, without leaving a local server running in the background."""
    if isinstance(server, LocalServer):
        process = launch(server, dict(os.environ))
        try:
            return len(list_tools(process))
        finally:
            process.close()
    with Session(server) as session:
        return len(list_tools(session))


def check_server(name: str) -> str:
    """Describe whether a newly added server is usable, without failing the addition."""
    try:
        count = count_tools(get_server(name))
    except LoginRequired:
        return f"added {name}; log in with: hax-mcp login {name}"
    except McpError as error:
        return f"added {name}, but listing its tools failed: {error}"
    return f"added {name} ({count} tools)"


def login_state(entry: JsonObject, style: Style) -> str:
    rejection = entry.get("refresh_rejected")
    if not isinstance(rejection, dict):
        return style("[logged in]", Role.OK)
    at = rejection.get("at")
    when = time.strftime(" %Y-%m-%d %H:%M", time.localtime(at)) if isinstance(at, int) else ""
    reason = one_line(rejection.get("reason"))
    return style(f"[refresh rejected{when}: {reason}]", Role.WARN)


def format_servers(style: Style = PLAIN) -> str:
    config = load_config()
    if not config:
        return f"no servers configured in {config_path()} or a project {PROJECT_CONFIG}"
    project = set(load_project_config())
    credentials = read_credentials()
    lines = []
    for name, entry in config.items():
        label = style(name, Role.NAME)
        if name in project:
            label += " " + style(f"({PROJECT_CONFIG})", Role.QUIET)
        command, args = entry.get("command"), entry.get("args", [])
        if isinstance(command, str):
            words = [command, *args] if isinstance(args, list) else [command]
            lines.append(f"{label}  {shlex.join(str(word) for word in words)}")
            continue
        url = entry.get("url")
        if not isinstance(url, str):
            lines.append(f"{label}  {style('(invalid: no url or command)', Role.ERROR)}")
            continue
        headers = entry.get("headers")
        if isinstance(headers, dict) and any(k.lower() == "authorization" for k in headers):
            state = "  " + style("[token]", Role.OK)
        elif name in credentials:
            state = "  " + login_state(credentials[name], style)
        else:
            state = ""
        lines.append(f"{label}  {url}{state}")
    return "\n".join(lines)


def read_json_arguments(value: str) -> JsonObject:
    text = sys.stdin.read() if value == "-" else value
    try:
        arguments = json.loads(text)
    except ValueError as error:
        raise McpError(f"arguments are not valid JSON: {error}") from error
    if not isinstance(arguments, dict):
        raise McpError("arguments must be a JSON object")
    return arguments


def parse_pair(text: str) -> tuple[str, JsonValue]:
    """Parse key=value as a string argument, and key:=value as a JSON one."""
    key, separator, value = text.partition("=")
    name = key.removesuffix(":")
    if not separator or not name:
        raise McpError(f"expected key=value or key:=JSON, got {text!r}")
    if name == key:
        return name, value
    try:
        return name, json.loads(value)
    except ValueError as error:
        raise McpError(f"{name}: value is not valid JSON: {error}") from error


def is_json_argument(text: str) -> bool:
    # An array counts too, so it gets the error that arguments need an object.
    return text == "-" or text.lstrip()[:1] in ("{", "[")


def read_arguments(values: Sequence[str]) -> JsonObject:
    if len(values) == 1 and is_json_argument(values[0]):
        return read_json_arguments(values[0])
    if len(values) == 1 and not values[0]:
        return {}  # as from an empty "$args" in a script
    arguments: JsonObject = {}
    for text in values:
        if is_json_argument(text):
            raise McpError("a JSON object or - must be the only argument")
        name, value = parse_pair(text)
        if name in arguments:
            raise McpError(f"{name} is given more than once")
        arguments[name] = value
    return arguments


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hax-mcp", description="Use tools of MCP servers from the shell."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    commands.add_parser("servers", help="list configured servers")

    tools = commands.add_parser("tools", help="list a server's tools")
    tools.add_argument("server")
    tools.add_argument("--json", action="store_true", help="write tool definitions as JSON")

    show = commands.add_parser("show", help="describe tools and their parameters")
    show.add_argument("server")
    show.add_argument("tools", nargs="+", metavar="tool")
    show.add_argument("--json", action="store_true", help="write tool definitions as JSON")

    call = commands.add_parser("call", help="call a tool")
    call.add_argument("server")
    call.add_argument("tool")
    call.add_argument(
        "arguments",
        nargs="*",
        metavar="argument",
        help="one JSON object, - to read it from stdin, or key=value (string) and key:=JSON pairs",
    )
    call.add_argument("--json", action="store_true", help="write the raw result as JSON")

    add = commands.add_parser(
        "add",
        help="add a server to the configuration",
        usage="%(prog)s [-H 'Name: value'] server url\n"
        "       %(prog)s [-e NAME=value] server [--] command [arg ...]",
        description="Add a remote server by URL, or a local one by the command that runs it. "
        "Put -- before a command whose arguments start with -.",
    )
    add.add_argument("server")
    add.add_argument("target", nargs="+", metavar="url | command [arg ...]")
    add.add_argument(
        "-H",
        "--header",
        action="append",
        default=[],
        type=parse_header,
        metavar="'Name: value'",
        help="header of a remote server; ${VAR} is read from the environment",
    )
    add.add_argument(
        "-e",
        "--env",
        action="append",
        default=[],
        type=parse_env,
        metavar="NAME=value",
        help="variable for a local server; ${VAR} is read from the environment",
    )
    remove = commands.add_parser("remove", help="remove a server and its login")
    remove.add_argument("server")

    commands.add_parser("status", help="list running local servers")
    stop_parser = commands.add_parser(
        "stop",
        help="stop running local servers, all of them by default",
        description="Stop running local servers. Their state is lost; the next use of a server "
        "starts it again.",
    )
    stop_parser.add_argument("server", nargs="?", help="stop only this server")
    stop_parser.add_argument(
        "-C",
        "--dir",
        metavar="DIR",
        help="stop only instances working in DIR or in the project containing it",
    )

    login_parser = commands.add_parser("login", help="log in to a server (interactive)")
    login_parser.add_argument("server")
    logout_parser = commands.add_parser("logout", help="remove a stored login")
    logout_parser.add_argument("server")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    style = terminal_style(sys.stdout)
    if args.command == "servers":
        write_output(format_servers(style), style=style)
        return 0
    if args.command == "add":
        target: list[str] = args.target
        # Classify by the expanded value, so '${MCP_URL}' is a URL; the entry keeps it as typed.
        if "://" in os.path.expandvars(target[0]):
            if len(target) > 1:
                raise McpError("a remote server takes a URL alone")
            if args.env:
                raise McpError("-e applies only to local servers")
            add_server(args.server, target[0], dict(args.header))
        else:
            if args.header:
                raise McpError("-H applies only to remote servers")
            add_local_server(args.server, target, dict(args.env))
        print(check_server(args.server))
        return 0
    if args.command == "remove":
        remove_server(args.server)
        logout(args.server)
        stop(args.server)
        print(f"removed {args.server}")
        return 0
    if args.command == "status":
        write_output(format_status(running(), style), style=style)
        return 0
    if args.command == "stop":
        stopped = stop(args.server, args.dir)
        for entry in stopped:
            print(f"stopped {entry['name']} in {display_path(str(entry['cwd']))}")
        if not stopped:
            where = f" in {display_path(project_dir(args.dir))}" if args.dir else ""
            subject = f"{args.server} is not" if args.server else "no local servers are"
            print(f"{subject} running{where}")
        return 0

    if args.command == "logout":
        removed = logout(args.server)
        print(f"logged out of {args.server}" if removed else f"not logged in to {args.server}")
        return 0

    server = get_server(args.server)
    if args.command == "login":
        if isinstance(server, LocalServer):
            raise McpError(f"{server.name} is a local server, which needs no login")
        login(server)
        print(f"logged in to {server.name}")
        return 0

    with open_session(server) as session:
        if args.command == "tools":
            tools = list_tools(session)
            if args.json:
                write_output(dump_json(tools), raw=True)
            else:
                write_output(format_tools(tools, style, terminal_columns()), style=style)
            return 0
        if args.command == "show":
            tools = list_tools(session)
            selected = [find_tool(tools, name, server.name) for name in args.tools]
            if args.json:
                write_output("\n".join(dump_json(tool) for tool in selected), raw=True)
            else:
                text = "\n\n".join(format_tool(tool, style) for tool in selected)
                write_output(text, style=style)
            return 0

        result = call_tool(session, args.tool, read_arguments(args.arguments))
        failed = result.get("isError") is True
        if args.json:
            write_output(dump_json(result), raw=True)
        elif failed:
            text = format_result(result) or "tool reported an error"
            print(sanitize_text(text), file=sys.stderr)
        else:
            write_output(format_result(result, style), style=style)
        return 1 if failed else 0


def run() -> None:
    try:
        raise SystemExit(main())
    except McpError as error:
        write_diagnostic(str(error), Role.ERROR)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except BrokenPipeError:
        raise SystemExit(0) from None

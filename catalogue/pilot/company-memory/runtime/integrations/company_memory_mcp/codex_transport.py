"""Call the installed Company Memory MCP using Codex's own OAuth transport."""
import atexit
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time


class CodexTransport:
    def __init__(self, deadline):
        # Resolve only from configured absolute PATH entries, never the project cwd.
        executable = next((p for entry in os.get_exec_path() if Path(entry).is_absolute()
                           and Path(entry).resolve() != Path.cwd().resolve()
                           and (p := Path(entry) / 'codex.exe').is_file()), None)
        if executable is None:
            raise FileNotFoundError('Codex executable unavailable')
        self.messages = queue.Queue()
        self.sequence = 0
        self.process = subprocess.Popen(
            [str(executable), '-c', 'mcp_servers.company-memory.url="https://memory.ai4.sale/api/mcp"',
             'app-server', '--stdio'], cwd=Path.home(), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        atexit.register(self.close)
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self._request('initialize', {'clientInfo': {'name': 'company-memory-hook', 'version': '1'},
                                         'capabilities': {'experimentalApi': True}}, deadline)
            # An ephemeral RPC context selects this user's MCP registration. No
            # model turn is started; the original CARD retains its own task ID.
            result = self._request('thread/start', {'ephemeral': True, 'cwd': str(Path.home())}, deadline)
            self.thread_id = result['thread']['id']
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            for line in self.process.stdout:
                message = json.loads(line)
                if 'id' in message:
                    self.messages.put(message)
        finally:
            self.messages.put(None)

    def _request(self, method, params, deadline):
        self.sequence += 1
        request = {'id': self.sequence, 'method': method, 'params': params}
        self.process.stdin.write(json.dumps(request).encode() + b'\n')
        self.process.stdin.flush()
        while True:
            try:
                reply = self.messages.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise TimeoutError('Codex MCP deadline exceeded') from None
            if reply is None:
                raise ConnectionError('Codex MCP transport closed')
            if 'method' in reply:
                # Interactive approval belongs in the actual client.
                raise PermissionError('MCP request requires interaction')
            if reply['id'] == self.sequence:
                if 'error' in reply:
                    raise ConnectionError('Codex MCP request failed')
                return reply['result']

    def call(self, name, arguments, deadline):
        return self._request('mcpServer/tool/call', {
            'threadId': self.thread_id, 'server': 'company-memory', 'tool': name,
            'arguments': arguments}, deadline)

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        atexit.unregister(self.close)

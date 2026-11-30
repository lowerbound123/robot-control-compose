"""Private, inherited Unix streams between the local terminal and its RC parent."""
from concurrent.futures import Future
import itertools
import json
from queue import Queue, SimpleQueue
import socket
import threading


class Link:
    """A JSON record per line. JSON escapes embedded newlines in logs and commands."""
    def __init__(self, sock):
        self.socket = sock
        self.reader = sock.makefile('rb')
        self.write_lock = threading.Lock()

    def send(self, record):
        record = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        # POSIX filenames may contain surrogateescaped bytes. Escape those code
        # points in JSON while preserving ordinary Unicode text on the wire.
        data = record.encode('utf-8', 'backslashreplace') + b'\n'
        with self.write_lock:
            self.socket.sendall(data)

    def receive(self):
        data = self.reader.readline()
        if not data:
            raise EOFError('本地终端连接已关闭')
        return json.loads(data)

    def close(self):
        self.shutdown()
        self.socket.close()
        self.reader.close()

    def shutdown(self):
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class Requests:
    """UI callbacks only enqueue. Each lane retains submission order on the wire."""
    def __init__(self, link, disconnected, name):
        self.link = link
        self.disconnected = disconnected
        self.outgoing = SimpleQueue()
        self.pending = {}
        self.lock = threading.RLock()
        self.serial = itertools.count()
        self.closed = False
        self.writer = threading.Thread(target=self._write, name=f'tui-{name}-send', daemon=True)
        self.reader = threading.Thread(target=self._read, name=f'tui-{name}-receive', daemon=True)

    def start(self):
        self.writer.start()
        self.reader.start()

    def submit(self, method, params):
        future = Future()
        # Once admitted locally the FIFO owns this command, even if its caller
        # stops waiting for the reply.
        future.set_running_or_notify_cancel()
        with self.lock:
            if self.closed:
                future.set_exception(ConnectionError('RC 连接已关闭'))
            else:
                number = next(self.serial)
                self.pending[number] = future
                self.outgoing.put((number, method, params))
        return future

    def _write(self):
        try:
            while (item := self.outgoing.get()) is not None:
                self.link.send(item)
        except (OSError, ValueError, TypeError) as exc:
            self.disconnected(exc)

    def _read(self):
        try:
            while True:
                number, error, result = self.link.receive()
                with self.lock:
                    future = self.pending.pop(number)
                if error is None:
                    future.set_result(result)
                else:
                    future.set_exception(RuntimeError(error))
        except (EOFError, OSError, KeyError, ValueError, TypeError) as exc:
            self.disconnected(exc)

    def stop(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            pending, self.pending = self.pending, {}
            self.outgoing.put(None)
        for future in pending.values():
            if not future.done():
                future.set_exception(ConnectionError('RC 连接已关闭'))


class DisplayPeer:
    def __init__(self, state, commands, queries):
        self.display = state
        self.state = {}
        self.events = Queue(maxsize=10000)
        self.done = threading.Event()
        self.closing = threading.Event()
        self.error = None
        self.commands = Requests(commands, self._disconnect, 'commands')
        self.queries = Requests(queries, self._disconnect, 'queries')
        self.reader = threading.Thread(target=self._receive_display, name='tui-state', daemon=True)

    def start(self):
        self.commands.start()
        self.queries.start()
        initial = self.display.receive()
        self.reader.start()
        return initial

    def request(self, method, **params):
        lane = self.queries if method.startswith('query_') else self.commands
        return lane.submit(method, params)

    def _receive_display(self):
        try:
            while not self.closing.is_set():
                state, events, finished = self.display.receive()
                self.state = state
                for event in events:
                    self.events.put(event)
                if finished:
                    self.done.set()
                    return
        except (EOFError, OSError, ValueError, TypeError) as exc:
            self._disconnect(exc)

    def _disconnect(self, exc):
        if not self.closing.is_set() and not self.done.is_set():
            self.error = exc
        self.done.set()
        self.commands.stop()
        self.queries.stop()

    def close(self):
        self.closing.set()
        self._disconnect(None)
        for link in (self.display, self.commands.link, self.queries.link):
            link.close()

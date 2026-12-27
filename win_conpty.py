"""Windows pseudoconsole with separate blocking reader, writer and process waiter."""
import codecs
import ctypes as ct
from ctypes import wintypes as w
import hashlib
import msvcrt
import os
from pathlib import Path
import queue
import sysconfig
import threading

from workbench_network import bind, close, kernel


class StartupInfoEx(ct.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
        ("x", w.DWORD), ("y", w.DWORD), ("width", w.DWORD), ("height", w.DWORD),
        ("cols", w.DWORD), ("rows", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
        ("show", w.WORD), ("reserved_length", w.WORD), ("reserved_bytes", w.LPVOID),
        ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE), ("attributes", w.LPVOID)
    ]


class ProcessInfo(ct.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


init_list = bind(kernel, "InitializeProcThreadAttributeList", w.BOOL, w.LPVOID, w.DWORD, w.DWORD,
                 ct.POINTER(ct.c_size_t))
update_list = bind(kernel, "UpdateProcThreadAttribute", w.BOOL, w.LPVOID, w.DWORD, ct.c_size_t,
                   w.LPVOID, ct.c_size_t, w.LPVOID, w.LPVOID)
delete_list = bind(kernel, "DeleteProcThreadAttributeList", None, w.LPVOID)
create_process = bind(kernel, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, w.LPVOID, w.LPVOID,
                      w.BOOL, w.DWORD, w.LPVOID, w.LPCWSTR, ct.POINTER(StartupInfoEx), ct.POINTER(ProcessInfo))
wait = bind(kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
exit_code = bind(kernel, "GetExitCodeProcess", w.BOOL, w.HANDLE, w.LPDWORD)
AVAILABLE = hasattr(kernel, "CreatePseudoConsole")


def console_library():
    """Use the paired Microsoft runtime. The Windows 10 inbox host loses VT scroll regions."""
    if sysconfig.get_platform() != "win-amd64":
        return kernel
    root = Path(__file__).resolve().parent / "native" / "conpty-x64"
    expected = {
        "conpty.dll": "0942fb3251d93a0da10fdb14a67addd841ed884fa2e3198edebcf11a226d6a12",
        "OpenConsole.exe": "df8593637a0609b291633c5652bdf887b3d7375c2e68194f56a6593525744980",
    }
    try:
        for name, digest in expected.items():
            if hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
                return kernel
        return ct.WinDLL(str(root / "conpty.dll"), use_last_error=True)
    except OSError:
        return kernel


console_api = console_library() if AVAILABLE else kernel
PACKAGED = console_api is not kernel
if AVAILABLE:
    prefix = "Conpty" if PACKAGED else ""
    create_console = bind(console_api, prefix + "CreatePseudoConsole", ct.c_long, w._COORD, w.HANDLE, w.HANDLE,
                          w.DWORD, ct.POINTER(w.HANDLE))
    resize_console = bind(console_api, prefix + "ResizePseudoConsole", ct.c_long, w.HANDLE, w._COORD)
    close_console = bind(console_api, prefix + "ClosePseudoConsole", None, w.HANDLE)


def spawn(console, application, command, cwd, environment):
    size = ct.c_size_t()
    init_list(None, 1, 0, ct.byref(size))
    attributes = ct.create_string_buffer(size.value)
    if not init_list(attributes, 1, 0, ct.byref(size)):
        raise ct.WinError(ct.get_last_error())
    try:
        # PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE takes the HPCON itself.
        if not update_list(attributes, 0, 0x00020016, console, ct.sizeof(w.HANDLE), None, None):
            raise ct.WinError(ct.get_last_error())
        startup = StartupInfoEx(cb=ct.sizeof(StartupInfoEx), attributes=ct.addressof(attributes))
        process = ProcessInfo()
        block = "\0".join(f"{key}={environment[key]}" for key in sorted(environment, key=str.upper))
        env = ct.create_unicode_buffer(block + "\0")
        flags = 0x00080000 | 0x00000400  # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
        if not create_process(str(application), ct.create_unicode_buffer(command), None, None, False, flags,
                              env, str(cwd), ct.byref(startup), ct.byref(process)):
            raise ct.WinError(ct.get_last_error())
        close(process.thread)
        return process.process
    finally:
        delete_list(attributes)


class PseudoConsole:
    def __init__(self, application, command, cwd, environment, size, output, finished, resized):
        if not AVAILABLE:
            raise OSError("ConPTY unavailable")
        self.size = size
        self.commands = queue.Queue(maxsize=128)
        self.closing = threading.Event()
        self.stop_lock = threading.Lock()
        self.console_lock = threading.Lock()
        self.output = output
        self.finished = finished
        self.resized = resized
        self.stop_reason = None
        self.console = w.HANDLE()
        pipe_in, self.writer = os.pipe()
        try:
            self.reader, pipe_out = os.pipe()
        except OSError:
            os.close(pipe_in)
            os.close(self.writer)
            raise
        try:
            # PSEUDOCONSOLE_GLYPH_WIDTH_WCSWIDTH matches the terminal's character-cell model.
            flags = 0x10 if PACKAGED else 0
            result = create_console(w._COORD(*size), msvcrt.get_osfhandle(pipe_in),
                                    msvcrt.get_osfhandle(pipe_out), flags, ct.byref(self.console))
            if result < 0:
                raise ct.WinError(result)
            self.process = spawn(self.console, application, command, cwd, environment)
        except Exception:
            os.close(self.writer)
            os.close(self.reader)
            if self.console:
                close_console(self.console)
            raise
        finally:
            os.close(pipe_in)
            os.close(pipe_out)
        self.reader_thread = threading.Thread(target=self.read, daemon=True)
        self.reader_thread.start()
        threading.Thread(target=self.write, daemon=True).start()
        threading.Thread(target=self.reap, daemon=True).start()

    def send(self, data):
        if self.closing.is_set():
            raise BrokenPipeError()
        self.commands.put_nowait(data)

    def stop(self, reason="requested"):
        with self.stop_lock:
            if self.closing.is_set():
                return
            self.stop_reason = reason
            self.closing.set()
            try:
                self.commands.put_nowait(None)
            except queue.Full:
                pass
        # The writer may be blocked on a full input pipe. Close independently
        # and keep draining output until the console disconnects the client.
        threading.Thread(target=self.disconnect, daemon=True).start()

    def disconnect(self):
        with self.console_lock:
            close_console(self.console)

    def read(self):
        decoder = codecs.getincrementaldecoder("utf8")("replace")
        reason = "output_eof"
        try:
            while chunk := os.read(self.reader, 32768):
                self.output(decoder.decode(chunk))
        except OSError as error:
            reason = f"output_error:{error.errno}"
        finally:
            os.close(self.reader)
            self.stop(reason)

    def resize(self, size):
        # A failed resize is not a broken input pipe. Keep the last valid
        # grid and continue processing keystrokes on the same console.
        with self.console_lock:
            if self.closing.is_set():
                return
            previous = self.size
            try:
                result = resize_console(self.console, w._COORD(*size)) if size != previous else 0
                if result < 0:
                    raise ct.WinError(result)
                self.size = size
                code = 0
            except OSError as error:
                code = getattr(error, "winerror", None) or error.errno or -1
        self.resized(previous, size, code)

    def write(self):
        reason = "input_closed"
        try:
            while not self.closing.is_set():
                command = self.commands.get()
                if command is None:
                    break
                if isinstance(command, tuple):
                    self.resize(command)
                else:
                    pending = memoryview(command)
                    while pending and not self.closing.is_set():
                        written = os.write(self.writer, pending)
                        if not written:
                            return
                        pending = pending[written:]
        except OSError as error:
            reason = f"input_error:{error.errno}"
        finally:
            os.close(self.writer)
            self.stop(reason)

    def reap(self):
        status = wait(self.process, 0xffffffff)
        code = w.DWORD()
        if not exit_code(self.process, ct.byref(code)):
            code.value = 0xffffffff
        close(self.process)
        self.stop("process_exit" if status == 0 else f"wait_error:{status}")
        self.reader_thread.join()
        self.finished(code.value)

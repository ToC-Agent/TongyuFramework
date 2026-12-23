"""Pure Python, bounded approval rendezvous; no Qt in the worker thread."""
import threading,time
from queue import SimpleQueue,Empty
from dataclasses import dataclass,field
from .api import BrainError

@dataclass
class Approval:
    title:str
    detail:str
    deadline:float
    done:threading.Event=field(default_factory=threading.Event)
    allowed:bool=False
    lock:threading.Lock=field(default_factory=threading.Lock)
    def resolve(self,allowed):
        with self.lock:
            if not self.done.is_set():
                self.allowed=bool(allowed and time.monotonic()<self.deadline)
                self.done.set()
    def wait(self):
        self.done.wait(max(0,self.deadline-time.monotonic()));self.resolve(False)
        return self.allowed

class ApprovalGate:
    def __init__(self):self.queue=SimpleQueue();self.closed=threading.Event()
    def approve(self,title,detail):
        if self.closed.is_set():raise BrainError('本次任务的飞书写入授权已关闭。')
        req=Approval(title,detail,time.monotonic()+45);self.queue.put(req)
        if not req.wait() or self.closed.is_set():raise BrainError('用户未批准该次飞书操作（拒绝或超时），未执行。')
    def take(self):
        while True:
            try:req=self.queue.get_nowait()
            except Empty:return None
            if not req.done.is_set() and not self.closed.is_set():return req
            req.resolve(False)
    def close(self):
        self.closed.set()
        while True:
            try:self.queue.get_nowait().resolve(False)
            except Empty:break

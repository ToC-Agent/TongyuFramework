"""Pure UI performance helpers. Never truncate persisted chat text."""
from time import monotonic


def responsive_columns(width, minimum=315, gap=14, maximum=3):
    return max(1, min(maximum, (max(1, int(width))+gap)//(minimum+gap)))


def rich_block_style(text_chars, turns=1):
    return text_chars <= 16000 and turns <= 8


class DeltaBatch:
    """Coalesce transport chunks before emitting cross-thread Qt signals."""
    def __init__(self, emit, interval=.08, max_chars=8192, clock=monotonic):
        self.emit=emit;self.interval=interval;self.max_chars=max_chars;self.clock=clock
        self.parts=[];self.size=0;self.last=clock()
    def add(self,text):
        if not text:return
        self.parts.append(text);self.size+=len(text)
        if self.size>=self.max_chars or self.clock()-self.last>=self.interval:self.flush()
    def flush(self):
        if not self.parts:return
        text=''.join(self.parts);self.parts=[];self.size=0;self.last=self.clock();self.emit(text)


def stream_batched(stream, sid, wire, emit, progress, **options):
    batch=DeltaBatch(emit)
    try:return stream(sid,wire,batch.add,progress,**options)
    finally:batch.flush()

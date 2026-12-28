"""General benchmark (pyperformance-style): OOP task scheduler simulation."""

DEFAULT_N = 40000


class Packet:
    __slots__ = ("link", "ident", "kind", "datum", "data")

    def __init__(self, link, ident, kind):
        self.link = link
        self.ident = ident
        self.kind = kind
        self.datum = 0
        self.data = [0, 0, 0, 0]

    def append_to(self, queue):
        self.link = None
        if queue is None:
            return self
        cur = queue
        while cur.link is not None:
            cur = cur.link
        cur.link = self
        return queue


class Task:
    def __init__(self, ident, queue):
        self.ident = ident
        self.queue = queue
        self.waiting = queue is None

    def add_packet(self, pkt):
        self.queue = pkt.append_to(self.queue)
        self.waiting = False

    def step(self, scheduler):
        raise NotImplementedError


class WorkerTask(Task):
    def __init__(self, ident, queue):
        super().__init__(ident, queue)
        self.dest = 2
        self.count = 0

    def step(self, scheduler):
        pkt = self.queue
        if pkt is None:
            self.waiting = True
            return
        self.queue = pkt.link
        self.dest = 3 if self.dest == 2 else 2
        pkt.ident = self.dest
        pkt.datum = 0
        for i in range(4):
            self.count = (self.count + 1) % 26
            pkt.data[i] = self.count + 65
        scheduler.enqueue(pkt)


class HandlerTask(Task):
    def __init__(self, ident, queue):
        super().__init__(ident, queue)
        self.handled = 0

    def step(self, scheduler):
        pkt = self.queue
        if pkt is None:
            self.waiting = True
            return
        self.queue = pkt.link
        self.handled += sum(pkt.data)
        pkt.ident = 1
        scheduler.enqueue(pkt)


class Scheduler:
    def __init__(self):
        self.tasks = {}
        self.order = []
        self.dispatches = 0

    def register(self, task):
        self.tasks[task.ident] = task
        self.order.append(task)

    def enqueue(self, pkt):
        self.tasks[pkt.ident].add_packet(pkt)

    def run(self, steps):
        idx = 0
        n_tasks = len(self.order)
        for _ in range(steps):
            task = self.order[idx]
            idx = (idx + 1) % n_tasks
            if not task.waiting:
                task.step(self)
                self.dispatches += 1


def prepare(n):
    return n


def run(n):
    sched = Scheduler()
    q = None
    for i in range(4):
        q = Packet(q, 1, i % 2)
    w = WorkerTask(1, q)
    h1 = HandlerTask(2, None)
    h2 = HandlerTask(3, None)
    sched.register(w)
    sched.register(h1)
    sched.register(h2)
    sched.run(n * 10)
    return (sched.dispatches, h1.handled + h2.handled)


def verify(result, n):
    dispatches, handled = result
    assert dispatches > 0 and handled > 0, f"bad scheduler output: {result}"

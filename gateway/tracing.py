"""Nonblocking ASGI trace collection; spool writer is off the request path."""
import asyncio
import time
from uuid import uuid4


class TraceEmitter:
    def __init__(self,store,capacity=2048):
        self.store=store
        self.capacity=capacity
        self.queue=None
        self.task=None
        self.dropped=0

    async def start(self):
        self.queue=asyncio.Queue(maxsize=self.capacity)
        self.task=asyncio.create_task(self.run())

    def submit(self,event):
        try:
            self.queue.put_nowait(event)
        except (asyncio.QueueFull,AttributeError):
            self.dropped+=1

    async def run(self):
        while True:
            batch=[await self.queue.get()]
            while len(batch)<100:
                try:
                    batch.append(self.queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            try:
                await asyncio.to_thread(self.store.enqueue,batch)
            except Exception:
                self.dropped+=len(batch)
            finally:
                for _ in batch:
                    self.queue.task_done()

    async def stop(self):
        if self.task:
            try:
                await asyncio.wait_for(self.queue.join(),timeout=5)
            except TimeoutError:
                pass
            self.task.cancel()
            await asyncio.gather(self.task,return_exceptions=True)


class TraceMiddleware:
    def __init__(self,app,emitter):
        self.app,self.emitter=app,emitter

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http" or scope["path"]!="/v1/chat/completions":
            return await self.app(scope,receive,send)
        started=time.perf_counter()
        event={"id":uuid4().hex,"created_at":time.time(),"team_id":None,"route":None,
               "provider":None,"status":500,"prompt_tokens":0,"completion_tokens":0,
               "cost_inr":0.0,"estimated_unknown_inr":0.0,"cache":"BYPASS","fallback":False,
               "provider_ms":0.0,"redactions":0,"prompt_name":None,"prompt_version":None}
        scope.setdefault("state",{})["trace"]=event

        async def wrapped(message):
            if message["type"]=="http.response.start":
                event["status"]=message["status"]
                headers=dict(message.get("headers",[]))
                event["provider"]=headers.get(b"x-tomato-provider",b"").decode() or event["provider"]
                event["cache"]=headers.get(b"x-tomato-cache",b"BYPASS").decode()
                event["fallback"]=headers.get(b"x-tomato-fallback",b"false")==b"true"
                message["headers"]=[*message.get("headers",[]),(b"x-tomato-trace-id",event["id"].encode())]
                if event["prompt_version"] is not None:
                    message["headers"].append((b"x-tomato-prompt-version",str(event["prompt_version"]).encode()))
            await send(message)

        try:
            await self.app(scope,receive,wrapped)
        except asyncio.CancelledError:
            event["status"]=499
            raise
        finally:
            event["latency_ms"]=round((time.perf_counter()-started)*1000,3)
            event["provider_ms"]=round(event["provider_ms"],3)
            self.emitter.submit(event)

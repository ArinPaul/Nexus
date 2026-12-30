"""Send one autocomplete RPC to a separate Python process on this machine."""

import argparse
import multiprocessing
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.index import Trie


class Autocomplete(rpc.SearchServicer):
    def __init__(self):
        self.trie = Trie()
        for word in ("car", "card", "care", "cat"):
            self.trie.add(word)

    def Suggest(self, request, context):
        if not 1 <= request.k <= 100:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "k must be 1 through 100")
        prefix = request.text.casefold()
        if not re.fullmatch(r"\w{1,128}", prefix):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected one word prefix")
        words = self.trie.suggest(prefix, request.k)
        return pb.Words(terms=words)


def serve(ready, stop):
    with ThreadPoolExecutor(max_workers=2) as pool:
        server = grpc.server(pool)
        rpc.add_SearchServicer_to_server(Autocomplete(), server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        try:
            ready.send(port)
            stop.wait()
        finally:
            server.stop(1).wait()


@contextmanager
def local_server():
    spawn = multiprocessing.get_context("spawn")
    reader, writer = spawn.Pipe(duplex=False)
    stop = spawn.Event()
    child = spawn.Process(target=serve, args=(writer, stop), daemon=True)
    child.start()
    writer.close()
    try:
        if not reader.poll(10):
            raise TimeoutError("Server did not start in 10 seconds")
        port = reader.recv()
        yield f"127.0.0.1:{port}"
    finally:
        reader.close()
        stop.set()
        child.join(timeout=3)
        if child.is_alive():
            child.terminate()
            child.join()


def show(label, message):
    payload = message.SerializeToString()
    print(f"{label} ({len(payload)} bytes): {payload.hex(' ') or '<empty>'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", nargs="?", default="ca")
    parser.add_argument("-k", type=int, default=3)
    args = parser.parse_args()
    try:
        request = pb.Query(text=args.prefix, k=args.k)
        show("Query", request)
        with local_server() as target, grpc.insecure_channel(target) as channel:
            stub = rpc.SearchStub(channel)
            reply = stub.Suggest(request, timeout=3)
            show("Words", reply)
            print("Suggestions:", list(reply.terms))
    except grpc.RpcError as exc:
        parser.error(f"{exc.code().name}: {exc.details()}")
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

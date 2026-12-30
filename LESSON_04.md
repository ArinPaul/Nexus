# Lesson 4 · Follow a gRPC call from Python to Python

In [Lesson 3](LESSON_03.md), the caller and the trie lived in one process. Here the client has no access to the server's trie. Its only knowledge of autocomplete comes from a shared contract. Try the exercise with Docker stopped or running. It uses its own temporary loopback port and a four-word vocabulary.

## 1. Run the call

Run these commands in the Nexus directory. The first regenerates the Python files. The second starts a client, launches a separate server, makes one RPC and cleans up.

```sh
make proto
.venv/bin/python -m nexus.lesson_grpc
```

### Observed output

```text
Query (6 bytes): 0a 02 63 61 10 03
Words (17 bytes): 0a 03 63 61 72 0a 04 63 61 72 64 0a 04 63 61 72 65
Suggestions: ['car', 'card', 'care']
```

An RPC is a remote procedure call. The stub gives you a Python method to invoke. Underneath that call, gRPC routes a message to the other process and waits for a reply or error. Protobuf supplies the message definitions and their binary encoding.

```text
Client process                            Server process
Query(text="ca", k=3)                     Autocomplete service
        │                                          ▲
        ▼                                          │
SearchStub.Suggest  ──── /nexus.Search/Suggest ──► Suggest
        ▲                                          │
        │                                          ▼
Words(terms=[...])  ◄────── gRPC response ───────  trie.suggest("ca", 3)
```

The application prints the bytes from SerializeToString on each Python message. These counts cover the Protobuf payload alone. gRPC adds message framing and HTTP/2 transport overhead. The demo does not capture network packets.

## 2. Read the shared contract

This is the public part of [nexus/api.proto](nexus/api.proto). The same file also defines the private Partition service used in the next lesson.

```proto
syntax = "proto3";
package nexus;

message Document {
  string id = 1;
  string text = 2;
}
message Ack {}
message Query {
  string text = 1;
  uint32 k = 2;
  double semantic_weight = 3;
}
message Hit {
  string id = 1;
  double score = 2;
  double bm25 = 3;
  double cosine = 4;
}
message Results { repeated Hit hits = 1; }
message Words { repeated string terms = 1; }

service Search {
  rpc Upsert(Document) returns (Ack);
  rpc Find(Query) returns (Results);
  rpc Suggest(Query) returns (Words);
}
```

* **syntax** selects proto3. **package** supplies the namespace nexus in the RPC path.
* **message** defines a record. In Query, text is a UTF-8 string, k is an unsigned 32-bit integer and semantic_weight is a double used for hybrid search.
* The numbers after the equals signs are field identifiers. For example, k = 2 says which field carries the limit. You set its value when constructing a Query. Keep field identifiers stable when evolving the schema.
* **repeated string** lets Words carry zero or more strings. **Ack** is a valid message with no fields.
* **service** groups remote methods. Suggest takes one Query and returns one Words. This pattern is called a unary RPC. Upsert and Find are other methods on the same service.

## 3. Generate and inspect the Python code

Here is what make proto runs.

```sh
.venv/bin/python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. nexus/api.proto
```

The interpreter runs the installed compiler module. The -I. option makes the project root the import root. The two output flags place generated files under nexus.

| File | What it provides |
|---|---|
| [api_pb2.py](nexus/api_pb2.py) | Query, Words and the other message classes |
| [api_pb2_grpc.py](nexus/api_pb2_grpc.py) | SearchStub, SearchServicer, the server registration helper and their Partition equivalents |

These files are generated locally and ignored by Git. Edit the schema and regenerate them when the contract changes. Here is the generated client binding from SearchStub.

```python
        self.Suggest = channel.unary_unary(
                '/nexus.Search/Suggest',
                request_serializer=nexus_dot_api__pb2.Query.SerializeToString,
                response_deserializer=nexus_dot_api__pb2.Words.FromString,
                _registered_method=True)
```

The path selects the package, service and method. The request serializer turns the Query into bytes. The response deserializer constructs Words from the returned bytes. The generated server registration helper uses the reverse pair.

```python
            'Suggest': grpc.unary_unary_rpc_method_handler(
                    servicer.Suggest,
                    request_deserializer=nexus_dot_api__pb2.Query.FromString,
                    response_serializer=nexus_dot_api__pb2.Words.SerializeToString,
            ),
```

## 4. Decode the six bytes by hand

Try this in the project interpreter by running `.venv/bin/python`.

```python
from nexus import api_pb2 as pb

query = pb.Query(text="ca", k=3)
data = query.SerializeToString()
print(data.hex(" "))
print(pb.Query.FromString(data) == query)
```

The second print returns True. Each pair of hexadecimal digits in the first print represents a byte.

| Bytes | Interpretation |
|---|---|
| 0a | Field 1, length-delimited. Its tag is (1 × 8) + 2 = 10 decimal. |
| 02 | The string occupies two UTF-8 bytes. |
| 63 61 | The letters c and a. |
| 10 | Field 2, integer varint. Its tag is (2 × 8) + 0 = 16 decimal. |
| 03 | The limit 3 fits in one varint byte. |

The default semantic_weight of zero is omitted under this schema. The response repeats field 1 for each word. Each word here needs one tag byte and one length byte. Therefore car, card and care take (2 + 3) + (2 + 4) + (2 + 4) = 17 bytes. UTF-8 lengths count bytes, so you cannot assume one byte per letter for other inputs.

## 5. Build the two processes

The following snippets in sequence reproduce [nexus/lesson_grpc.py](nexus/lesson_grpc.py).

**Lines 1–13**  The docstring becomes CLI help. argparse reads arguments, multiprocessing starts the separate Python interpreter and re validates a prefix. ThreadPoolExecutor runs server handlers. The contextmanager decorator lets us use a with block for cleanup. pb and rpc are aliases for the generated modules.

```python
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
```

**Lines 16–29**  Subclass the generated base class. Build the trie once in the child. The handler receives a decoded Query and the RPC context. Abort on an invalid limit or prefix, case-fold the text, then reuse Lesson 3's lookup. The returned Words object is serialized automatically. Only Suggest is implemented in this teaching service. The real coordinator implements all three methods.

```python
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
```

**Lines 32–42**  Build a server with two worker threads and register the handler. The address 127.0.0.1 restricts listening to this machine. Port zero asks the OS for a free port. Once started, the child announces the chosen port and waits. During shutdown, allow one second for outstanding work and wait for the server to stop.

```python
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
```

**Lines 45–52**  Choose spawn to start a fresh interpreter. A one-way pipe sends the port number to the parent. An event tells the child when to shut down. Query and reply data travel through gRPC. Close the parent's unused copy of the pipe writer.

```python
@contextmanager
def local_server():
    spawn = multiprocessing.get_context("spawn")
    reader, writer = spawn.Pipe(duplex=False)
    stop = spawn.Event()
    child = spawn.Process(target=serve, args=(writer, stop), daemon=True)
    child.start()
    writer.close()
```

**Lines 53–64**  Allow ten seconds for startup. Yield the target string to the caller. A finally block runs even on a failed call. Close the pipe, signal the child, and wait up to three seconds before terminating a stuck lesson process. This startup timeout is distinct from the RPC deadline.

```python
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
```

**Lines 67–69**  Serialize for inspection. len counts bytes and hex inserts spaces between them. An empty payload gets a visible label. The generated stub still performs its own serialization.

```python
def show(label, message):
    payload = message.SerializeToString()
    print(f"{label} ({len(payload)} bytes): {payload.hex(' ') or '<empty>'}")
```

**Lines 72–84**  Parse the optional prefix and limit. Create a Query, open a channel and construct the stub. The channel is plaintext and appropriate here only for a local exercise. Suggest waits up to three seconds. Print the response and convert its repeated terms container into a Python list. Leaving the with block closes the channel before stopping the server.

```python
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
```

**Lines 85–92**  A remote failure carries a gRPC status and details. A value outside the uint32 range can fail locally while building Query. Convert either failure into a readable command-line error. The main guard prevents the spawned interpreter from launching another client when it imports this module.

```python
    except grpc.RpcError as exc:
        parser.error(f"{exc.code().name}: {exc.details()}")
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
```

## 6. Compare failure with an empty success

Run each command separately. The last two deliberately exit with an error.

```sh
.venv/bin/python -m nexus.lesson_grpc CAR -k 2
.venv/bin/python -m nexus.lesson_grpc z
.venv/bin/python -m nexus.lesson_grpc ca -k 0
.venv/bin/python -m nexus.lesson_grpc ca -k -1
```

| Input | Outcome | Why |
|---|---|---|
| CAR, 2 | car and card | Server normalizes the prefix and stops at two words. |
| z, 3 | OK, empty list | No matching path. The Words payload is zero bytes. |
| ca, 0 | INVALID_ARGUMENT | Zero fits in uint32 and is omitted from the payload. The server reads the default zero and rejects it. |
| ca, −1 | Local ValueError handled by argparse | A negative value cannot be represented by uint32. The client never starts the server. |

An unknown prefix is a valid search. A failed RPC should be surfaced separately from a valid empty response. The demo also has no Find implementation, so calling it produces UNIMPLEMENTED.

## 7. Run and understand the tests

```sh
.venv/bin/python -m pytest -q tests/test_lesson_grpc.py
make check
```

Here is the complete [test module](tests/test_lesson_grpc.py). The first test checks the sample bytes for the installed serializer and round-trip decoding. In general compare decoded Protobuf messages for equality because field order need not be identical across encoders. The module-scoped fixture reuses a live child process and channel for the RPC tests. Yield hands the stub to the tests and cleanup runs at module exit.

The remaining cases cover case folding and limits, an empty success, three invalid inputs and an unimplemented RPC. The assertions inspect typed status codes so wording changes cannot break the error tests.

```python
import grpc
import pytest

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.lesson_grpc import local_server


def test_query_bytes():
    payload = bytes.fromhex("0a 02 63 61 10 03")
    query = pb.Query(text="ca", k=3)
    assert query.SerializeToString() == payload
    assert pb.Query.FromString(payload) == query
    assert pb.Query(text="ca", k=0).SerializeToString() == payload[:4]


@pytest.fixture(scope="module")
def client():
    with local_server() as target, grpc.insecure_channel(target) as channel:
        yield rpc.SearchStub(channel)


def test_remote_suggestions(client):
    reply = client.Suggest(pb.Query(text="ca", k=3), timeout=3)
    assert list(reply.terms) == ["car", "card", "care"]
    assert len(reply.SerializeToString()) == 17
    limited = client.Suggest(pb.Query(text="CAR", k=2), timeout=3)
    assert list(limited.terms) == ["car", "card"]


def test_empty_success(client):
    reply = client.Suggest(pb.Query(text="z", k=3), timeout=3)
    assert reply.SerializeToString() == b""


@pytest.mark.parametrize("text,k", [("ca", 0), ("ca", 101), ("", 3)])
def test_invalid_request(client, text, k):
    with pytest.raises(grpc.RpcError) as error:
        client.Suggest(pb.Query(text=text, k=k), timeout=3)
    assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT


def test_unimplemented_method(client):
    with pytest.raises(grpc.RpcError) as error:
        client.Find(pb.Query(text="car", k=1), timeout=3)
    assert error.value.code() == grpc.StatusCode.UNIMPLEMENTED
```

## 8. Connect the example to Nexus

Follow the same call in [client.py](nexus/client.py) and [server.py](nexus/server.py). The regular CLI connects to the coordinator. Its Suggest method asks every shard for Prefix results, deduplicates the words, sorts and truncates them. Each shard has its own trie. This lesson isolates the public RPC so you can see where the network boundary sits before exploring sharding.

**Exercise.** Predict the request size when you replace ca with car and keep k at 3. Run `.venv/bin/python -m nexus.lesson_grpc car`. The string grows by one byte and both tags and the length field still fit in a byte each. The request should be seven bytes.

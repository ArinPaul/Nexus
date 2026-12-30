"""Command-line access to the public API."""

import argparse

import grpc
from google.protobuf.json_format import MessageToJson

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus import transport


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default="127.0.0.1:50051")
    parser.add_argument("--tls-dir", help="client identity and trusted server roots")
    commands = parser.add_subparsers(required=True, dest="action")
    put = commands.add_parser("put")
    put.add_argument("id")
    put.add_argument("text")
    for name in ("find", "suggest"):
        cmd = commands.add_parser(name)
        cmd.add_argument("text")
        cmd.add_argument("-k", type=int, default=10)
        if name == "find":
            cmd.add_argument("--weight", type=float, default=0)
    args = parser.parse_args()
    with transport.channel(args.target, args.tls_dir) as ch:
        stub = rpc.SearchStub(ch)
        try:
            if args.action == "put":
                stub.Upsert(pb.Document(id=args.id, text=args.text), timeout=4)
                print("Indexed", args.id)
            elif args.action == "find":
                print(
                    MessageToJson(
                        stub.Find(
                            pb.Query(
                                text=args.text, k=args.k, semantic_weight=args.weight
                            ),
                            timeout=4,
                        )
                    )
                )
            else:
                print(
                    *stub.Suggest(pb.Query(text=args.text, k=args.k), timeout=4).terms,
                    sep="\n",
                )
        except (ValueError, grpc.RpcError) as exc:
            parser.error(str(exc))


if __name__ == "__main__":
    main()

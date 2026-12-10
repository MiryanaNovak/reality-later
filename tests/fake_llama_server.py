"""A stand-in for llama.cpp's llama-server, for the tests (test_local_models.py): the options the app uses, /health
(503 while "loading"), /v1/models and a streamed /v1/chat/completions.

It records what it was started with and each request it got beside the model file (<model>.starts.jsonl,
<model>.requests.jsonl). FAKE_LLAMA in its environment makes it misbehave: 'no-run' (it can't run on this
computer), 'crash-start' (it stops while loading the model), 'crash-answer' (it stops when asked something).
FAKE_CARDS: the graphics cards --list-devices finds, "Vulkan0=its name=MiB=MiB free;Vulkan1=..." (none if empty).
"""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HELP = '''usage: llama-server [options]
-m, --model FNAME        model path
--host HOST              ip address to listen
--port PORT              port to listen
-c, --ctx-size N         size of the prompt context
-t, --threads N          number of threads
-np, --parallel N        number of parallel sequences
-a, --alias STRING       model name for the API
--api-key KEY            API key to use for authentication
--no-webui               disable the Web UI
-dev, --device <dev1,..>  comma-separated list of devices to use for offloading
--list-devices           print list of available devices and exit
'''
LOADING = 0.3  # seconds of 503 at /health
SUMMARY = 'Mira asks for Brann; Seraphina says he left for Eldmoor, so they must cross the old bridge before dusk.'


def option(args, *names, default=None):
    for name in names:
        if name in args:
            return args[args.index(name) + 1]
    return default


def main(args):
    trouble = os.environ.get('FAKE_LLAMA', '')
    if trouble == 'no-run':
        print('error while loading shared libraries: libgomp.so.1: cannot open shared object file', file=sys.stderr)
        sys.exit(127)
    if '--version' in args:
        print('version: 9999 (fake)\nbuilt with the tests', file=sys.stderr)
        return
    if '--help' in args:
        print(HELP)
        return
    if '--list-devices' in args:  # (as llama.cpp prints them)
        cards = [c.split('=') for c in os.environ.get('FAKE_CARDS', '').split(';') if c]
        print(f'ggml_vulkan: Found {len(cards)} Vulkan devices:', file=sys.stderr)
        print('Available devices:')
        for card, name, total, free in cards:
            print(f'  {card}: {name} ({total} MiB, {free} MiB free)')
        if not cards:
            print('  (none)')
        return
    model = option(args, '-m', '--model')
    with open(model + '.starts.jsonl', 'a', encoding='utf-8') as f:
        f.write(json.dumps({'args': args, 'pid': os.getpid(), 'cwd': os.getcwd()}) + '\n')
    if trouble == 'crash-start':
        print('llama_model_load: error loading model: tensor data is not within the file bounds', flush=True)
        print('main: exiting due to model loading error', flush=True)
        sys.exit(1)
    key, alias = option(args, '--api-key'), option(args, '-a', '--alias', default=model)
    started = time.monotonic()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, status, body, kind='application/json'):
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            if key and self.headers.get('Authorization') != f'Bearer {key}':
                self.send(401, {'error': {'message': 'Invalid API Key', 'type': 'authentication_error'}})
                return False
            return True

        def do_GET(self):
            if self.path == '/health':
                loading = time.monotonic() - started < LOADING
                self.send(503 if loading else 200, {'status': 'loading model' if loading else 'ok'})
            elif self.path == '/v1/models' and self.authorized():
                self.send(200, {'data': [{'id': alias}]})
            elif self.path != '/v1/models':
                self.send(404, {'error': {'message': 'not found'}})

        def do_POST(self):
            if self.path != '/v1/chat/completions' or not self.authorized():
                return
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            with open(model + '.requests.jsonl', 'a', encoding='utf-8') as f:
                f.write(json.dumps({'body': body, 'pid': os.getpid()}) + '\n')
            if trouble == 'crash-answer':
                os._exit(3)
            system = body['messages'][0]['content'] if body['messages'][0]['role'] == 'system' else ''
            text = SUMMARY if 'You summarize' in system else 'Hello from the local model.'
            half = len(text) // 2
            events = [{'id': 'fake-1', 'model': alias, 'choices': [{'delta': {'content': text[:half]}}]},
                      {'id': 'fake-1', 'model': alias, 'choices': [{'delta': {'content': text[half:]},
                                                                    'finish_reason': 'stop'}]},
                      {'id': 'fake-1', 'model': alias, 'choices': [],
                       'usage': {'prompt_tokens': 120, 'completion_tokens': 20}}]
            stream = ''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n'
            self.send(200, stream, 'text/event-stream')

    ThreadingHTTPServer((option(args, '--host', default='127.0.0.1'), int(option(args, '--port'))),
                        Handler).serve_forever()


if __name__ == '__main__':
    main(sys.argv[1:])

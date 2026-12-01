# Not yet deployed

- v303: the worker queue (worker screen and Peek worker) is built with one lookup per kind instead of ~4 per title: 3.5 s to 0.14 s for humphrey's 4,415 titles. Test: `tools/test_queue_batched.py`.

Whoever changes code writes here what is waiting and why; the deploy tool
empties this file once the server is confirmed to be running it.

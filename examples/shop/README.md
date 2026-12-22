# shop

An application with a database: two instances take orders and store them in
[Valkey](https://valkey.io/). While the database is away they go on taking orders, and store them once
it is back. The test takes the database away. The application uses only Python's standard library.

| File | |
|---|---|
| `shop.py` | The application, and the commands `order` and `status` that the test uses |
| `wjtest.toml` | Two groups, `db` and `app`, the [network](../../docs/networks.md) they share, and its test |

## The test

```sh
cd examples/shop
wjtest network test
```

starts the database, then the two instances, runs the steps in `wjtest.toml` and removes everything.
The steps kill the database, start it again, and cut one instance off from it; no order may be lost.

`db` has no `command`: the image runs its own.

## By hand

```sh
wjtest network up
wjtest group exec app/1 -- python3 shop.py order 3
wjtest network kill shop/db
wjtest group exec app/1 -- python3 shop.py order 2     # 2 orders taken, 2 of them waiting for the database
wjtest group exec app/1 -- python3 shop.py status
wjtest network start shop/db
wjtest network logs shop
wjtest term --on alpine:3.23 --network shop            # a shell beside them: nc db 6379
wjtest network down shop
```

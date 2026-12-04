import asyncio
import sys

import ccxt

KEY = "ZMfQY3LoFnPfSoleI6"
SECRET = "BkMejPZylync754tlfS7JBJUzqirksqwXEIC"


async def main() -> None:
    creds = {"apiKey": KEY, "secret": SECRET}
    swap = ccxt.bybit({
        **creds,
        "options": {"defaultType": "swap"},
        "timeout": 30000,
    })
    spot = ccxt.bybit({
        **creds,
        "options": {"defaultType": "spot"},
        "timeout": 30000,
    })
    for name, ex in (("swap", swap), ("spot", spot)):
        ex.set_sandbox_mode(True)
        print(f"{name} host: {ex.urls['api']}")

    try:
        # Retry fetch_balance up to 3 times with backoff.
        bal = None
        for attempt in range(3):
            try:
                bal = await swap.fetch_balance()
                break
            except ccxt.RequestTimeout:
                if attempt < 2:
                    print(f"  fetch_balance timeout, retry {attempt + 1}/3...")
                    await asyncio.sleep(2 ** attempt)
                else:
                    raise

        if bal is None:
            print("RESULT: FAIL — balance unavailable after retries")
            return

        usdt = bal.get("USDT", {})
        print("USDT free:", usdt.get("free"), "total:", usdt.get("total"))
        print("positions:", await swap.fetch_positions())
        fr = await swap.fetch_funding_rate("BTC/USDT:USDT")
        print("BTC funding:", fr["fundingRate"], "interval:", fr.get("interval"))
        tick = await spot.fetch_ticker("BTC/USDT")
        print("spot last:", tick["last"])
        print("RESULT: PASS")
    except ccxt.AuthenticationError as e:
        print("RESULT: AUTH FAIL — wrong secret, or key is mainnet not testnet\n", e)
    except ccxt.PermissionDenied as e:
        print("RESULT: PERMISSION FAIL — check trade permissions\n", e)
    except Exception as e:
        print(f"RESULT: FAIL {type(e).__name__}\n", e)
    finally:
        swap.close()
        spot.close()


if __name__ == "__main__":
    asyncio.run(main())
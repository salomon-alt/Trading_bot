import os
import requests
import certifi

print("=== SSL DIAGNOSTICS ===")
print("SSL_CERT_FILE:", os.getenv("SSL_CERT_FILE"))
print("REQUESTS_CA_BUNDLE:", os.getenv("REQUESTS_CA_BUNDLE"))
print("Certifi bundle:", certifi.where())

for url in [
    "https://invest-public-api.tinkoff.ru",
    "https://api.telegram.org",
]:
    try:
        response = requests.get(url, timeout=15)
        print(url, "SSL OK, HTTP:", response.status_code)
    except requests.exceptions.SSLError as e:
        print(url, "SSL ERROR:", str(e))
    except Exception as e:
        print(url, "CONNECTION ERROR:", str(e))

print("=== END SSL DIAGNOSTICS ===")

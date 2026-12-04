# AutoChat – Messenger auto-reply & order system for F-Commerce

Each business owner gets an account and a dashboard. In the dashboard they:

1. add products (code/SKU, price, stock, sizes/colors, images),
2. write their business info (delivery time, payment methods, policies),
3. connect their Facebook Page with **Connect with Facebook**.

After that, the bot answers Messenger customers. It handles text, voice notes (transcribed), product photos
(matched against the shop's product images), and the 👍 sticker. It takes orders and saves everything
in **MySQL**: chats, customers, products, and orders. Owners see orders and chats in the panel,
and can pause the AI on any chat to reply themselves.

This is the Python/FastAPI replacement for the `Messenger Automation V2.json` n8n workflow. Google
Sheets and Google Docs are no longer used.

```
Facebook ──webhook──▶ /webhook/messenger ──▶ find shop by Page ID ──▶ save message (MySQL)
                                             │
            sticker 👍 → "Ok" · voice → Whisper · photo → DINOv2 match → vision-AI fallback
                                             ▼
                      OpenAI agent + tools: search_products / get_product / create_order
                                             ▼
                               reply via Send API ──▶ saved in MySQL ──▶ dashboard
```

## Install on your server (one command)

1. Upload `autochat.zip` and your `.env` to the server, e.g. `scp autochat.zip .env root@SERVER_IP:/root/`
2. On the server:
   ```bash
   cd /root && unzip -o autochat.zip -d autochat && cp .env autochat/ && cd autochat
   sudo bash install.sh
   ```

`install.sh` copies the app to `/opt/autochat`, installs the Python packages, and creates the MySQL database and tables.
It runs the app as the `autochat` service, adds your domain (from `BASE_URL`) to the web server that already serves
your PHP sites, and gets a free HTTPS certificate. Run it again any time to update to a new zip.

## Run locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
# optional, for product-photo matching (large download):
.venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu && .venv/bin/pip install -r requirements-vision.txt

cp .env.example .env      # then fill in the values (see below)
```

**MySQL.** Any MySQL 8 server works. Create a utf8mb4 database:

```sql
CREATE DATABASE autochat CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'autochat'@'localhost' IDENTIFIED BY 'a-strong-password';
GRANT ALL ON autochat.* TO 'autochat'@'localhost';
```

Or use Docker: `docker-compose up -d mysql` (with the compose plugin installed), or
`docker run -d --name autochat-mysql -e MYSQL_ROOT_PASSWORD=root -e MYSQL_DATABASE=autochat -e MYSQL_USER=autochat -e MYSQL_PASSWORD=autochat -p 127.0.0.1:3307:3306 mysql:8.4 --character-set-server=utf8mb4`
(port 3307 here, so it doesn't clash with a local MySQL on 3306).

Set `DATABASE_URL` in `.env` to match, then:

```bash
.venv/bin/alembic upgrade head                       # create tables
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000/register to create a shop account.

Facebook must reach the webhook over public HTTPS. In development, run `ngrok http 8000` and set `BASE_URL`
to the ngrok URL.

### `.env` values

| Key | What |
|---|---|
| `BASE_URL` | Public HTTPS URL of this server (used for the OAuth redirect and shown in Settings) |
| `SECRET_KEY` | Long random string that signs session cookies |
| `FERNET_KEY` | Encrypts Page access tokens in the DB. Generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. **Don't lose it**: if you do, every Page has to be reconnected |
| `DATABASE_URL` | `mysql+pymysql://user:pass@host:port/autochat?charset=utf8mb4` |
| `FB_APP_ID`, `FB_APP_SECRET` | From your Meta app |
| `FB_VERIFY_TOKEN` | Any random string. Enter the same one in the Meta webhook settings |
| `OPENAI_API_KEY` | OpenAI key. `OPENAI_CHAT_MODEL` defaults to `gpt-5-mini`; vision uses `gpt-4o`; voice uses `whisper-1` |

## Meta (Facebook) app setup — done once, by you as the platform owner

1. On developers.facebook.com, create an app of type **Business**. Add the **Messenger** and **Facebook Login for Business** products.
2. Under Facebook Login → Settings, add `https://YOUR_BASE_URL/facebook/callback` as a **Valid OAuth Redirect URI**.
3. Under Messenger → Webhooks, set the callback URL to `https://YOUR_BASE_URL/webhook/messenger` and the verify token to `FB_VERIFY_TOKEN`. Subscribe to `messages` and `messaging_postbacks`.
4. Owners connect their Pages from **Settings → Connect with Facebook**. The app requests `pages_show_list`,
   `pages_messaging`, and `pages_manage_metadata`, stores the Page token encrypted, and subscribes the Page to the webhook.
5. **Going live:** while the app is in Development mode, only people with a role on the app (admins, testers)
   can connect Pages and get replies. Before other businesses can use it, you need **Business Verification** and
   **App Review** for Advanced Access to `pages_messaging`, `pages_show_list`, and `pages_manage_metadata`.

Messenger rule: a Page may reply only within **24 hours** of the customer's last message. Manual replies from
the Inbox follow the same rule.

## Where things are

| Path | Purpose |
|---|---|
| `app/services/pipeline.py` | Webhook event → shop routing → dedupe → normalize (sticker/voice/photo/text) → agent → reply |
| `app/services/agent.py` | System prompt (ported from the n8n AI Agent node) and the OpenAI tool-calling loop |
| `app/services/tools.py` | `search_products`, `get_product`, `create_order`. **Prices and totals are computed from the DB**, never taken from the AI. Includes the stock check and a duplicate-order guard |
| `app/services/image_match.py` | `Image recognizar/matcher.py` refactored: embeddings stored per product image in MySQL, cached per shop |
| `app/services/messenger.py` | Graph API: Send API, profiles, OAuth, Page subscription |
| `app/routers/` | Dashboard pages + `/webhook/messenger` |
| `app/models.py` | MySQL schema (users, shops, facebook_pages, products, product_images, customers, conversations, messages, orders, order_items) |

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q                       # SQLite, no keys needed
TEST_DATABASE_URL="mysql+pymysql://autochat:autochat@127.0.0.1:3307/autochat_test?charset=utf8mb4" .venv/bin/python -m pytest -q
```

## Production notes

- Run behind HTTPS (nginx or Caddy) with `uvicorn --workers 2` or more. Webhook processing runs as a background task after
  Facebook gets its `200`. At higher volume, move `process_payload` to a queue worker (RQ, Celery, or ARQ).
- The per-conversation lock that keeps a customer's messages in order is per process. With several workers, two
  messages from the same customer can occasionally be processed out of order. A queue keyed by customer fixes this.
- The DINOv2 model takes ~1–2 s per photo on CPU and ~1 GB of RAM. Set `IMAGE_MATCH_ENABLED=false` to use only
  the vision-AI code reader.
- Back up MySQL and the `media/` folder (product images).

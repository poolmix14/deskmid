# DESKMID

**DESKMID** é um app web para baixar vídeos dos links que você mandar, na **qualidade máxima disponível**, usando múltiplos motores com fallback automático.

| Motor | Onde funciona | Observação |
|---|---|---|
| **yt-dlp** | YouTube, Instagram, TikTok, Twitter/X, Reddit, Vimeo, SoundCloud e +1000 sites | melhor qualidade, merge com ffmpeg |
| **browser-instagram** | Instagram (posts/reels públicos) | navegador real pela página embed, **sem login** |
| **browser-fdownloader** | Facebook (reels/videos públicos) | navegador real + fdownloader.net, **sem login** |

Se o primeiro motor falhar, o app tenta o próximo sozinho. O arquivo é exposto por HTTP e apagado automaticamente depois do TTL.
**Links**
- Demo (GitHub Pages): https://poolmix14.github.io/deskmid/
- Repositório: https://github.com/poolmix14/deskmid
- A UI do Pages pede a URL da API na primeira visita (ou use ?api=https://sua-api.com).

---

## Rodar local

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate     Linux/mac: source .venv/bin/activate
pip install -r requirements.txt

# ffmpeg é obrigatório para merge de audio+video (Windows: winget install Gyan.FFmpeg)
uvicorn app.main:app --reload --port 8000
```

Abra http://127.0.0.1:8000 — a UI é servida pela própria API.

## Rodar com Docker

```bash
docker compose up --build              # imagem padrão (yt-dlp)
docker compose up --build -f docker-compose.browser.yml   # + fallback do Facebook
```

## Variáveis de ambiente

| Variável | Padrão | Descrição |
|---|---|---|
| `PORT` | `8000` | porta HTTP |
| `DATA_DIR` | `./data` | onde os arquivos ficam (use volume) |
| `MAX_CONCURRENT` | `2` | downloads simultâneos |
| `MAX_FILE_MB` | `2048` | tamanho máximo por arquivo |
| `MAX_DURATION_S` | `10800` | duração máxima (3h) |
| `JOB_TTL_MIN` | `30` | minutos até apagar o arquivo |
| `RATE_LIMIT_PER_MIN` | `10` | requisições por minuto por IP |
| `ALLOW_ORIGINS` | `*` | CORS (coloque seu domínio em produção) |
| `ALLOW_PRIVATE_IPS` | `0` | libere IPs internos só em dev |
| `ENABLE_BROWSER_ENGINE` | `1` | liga o motor de navegador |
| `CHROMIUM_PATH` | — | caminho do Chromium (opcional) |
| `COOKIES_FILE` | — | `cookies.txt` opcional para conteúdo com sessão |

## API

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/api/health` | status do serviço |
| `GET` | `/api/engines` | motores disponíveis e qualidades |
| `POST` | `/api/analyze` | analisa o link e devolve as qualidades disponíveis |
| `POST` | `/api/jobs` | cria download `{url, mode}` → `{id, key}` |
| `GET` | `/api/jobs/{id}?k=KEY` | progresso, log, metadados |
| `GET` | `/api/jobs/{id}/file?k=KEY` | baixa o arquivo |
| `DELETE` | `/api/jobs/{id}?k=KEY` | apaga o job e o arquivo |
| `POST` | `/api/jobs/{id}/purge?k=KEY` | apaga na hora (chamado ao sair da página) |
| `GET` | `/api/docs` | documentação interativa (OpenAPI) |

## Privacidade

- **Não existe lista de downloads**: a rota de listagem foi removida da API.
- Cada job nasce com uma **chave secreta**: sem ela ninguem consulta nem baixa o arquivo.
- Ao sair da página o navegador chama `POST /api/jobs/{id}/purge` e o servidor apaga o arquivo na hora.
- TTL de 30 min como rede de segurança (arquivo órfão também é apagado).
- Para baixar de novo é preciso **analisar** o link novamente.

`mode`: `max` (máxima), `2160`, `1440`, `1080`, `720`, `480`, `audio` (MP3 192k).

Exemplo:

```bash
curl -X POST http://localhost:8000/api/jobs \
  -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=jNQXAC9IVRw","mode":"max"}'
```

## Publicar no GitHub

```bash
git init
git add .
git commit -m "feat: app web multi-motor para download de video"
git branch -M main
git remote add origin https://github.com/<seu-usuario>/deskmid.git
git push -u origin main
```

**Importante:** o GitHub Pages é estático — ele serve **apenas a interface**. O download precisa de um backend com yt-dlp/ffmpeg/Chromium.

### Opção A — tudo no GitHub (recomendado)
1. Publique o backend em um host de containers: **Render**, **Railway**, **Fly.io**, **Hetzner/VPS** ou **GitHub Actions + Cloudflare Tunnel**.
2. No `Dockerfile.browser` (imagem com Chromium) o fallback do Facebook funciona igual.
3. Defina `ALLOW_ORIGINS` com o domínio do seu front.

### Opção B — UI no Pages + API separada
1. Copie `app/static/index.html` para `docs/index.html` (já existe uma versão pronta em `docs/`).
2. No repositório: **Settings → Pages → Source: branch `main`, folder `/docs`**.
3. A UI pede a URL da API na primeira visita (ou use `?api=https://sua-api.com`).

## Segurança

- Anti-SSRF: só `http/https`, bloqueia host/IP privado (desligue com `ALLOW_PRIVATE_IPS=1` em dev).
- Rate limit por IP, limite de tamanho/duração, expiração automática de arquivos.
- Sem cookies por padrão: conteúdo privado ou protegido por DRM **não** é contornado.

## Uso responsável

Baixe apenas material que você possui ou tem autorização para usar. O projeto é uma ferramenta técnica (o mesmo núcleo do `yt-dlp`, que é open source) — a responsabilidade pelo uso é de quem opera.

## Testes

```bash
pip install pytest httpx
python -m pytest -q
```

## Licença

MIT.
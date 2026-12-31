# Agente de pedidos por WhatsApp para una distribuidora

Asistente conversacional que atiende a las bodegas clientes de una distribuidora mayorista: cotiza con los precios y el stock del catálogo, registra pedidos, consulta su estado, responde preguntas sobre los documentos de la empresa (RAG) y deriva a un asesor cuando hace falta. Funciona en un chat web (para la demo) y en WhatsApp mediante la WhatsApp Cloud API. La distribuidora, su catálogo y sus políticas son ficticios.

**Stack:** Python, FastAPI, SQLite (FTS5), API de Claude (tool use), WhatsApp Cloud API, HTML y JavaScript.

## Cómo funciona

```
Cliente (WhatsApp / chat web)
        │  mensaje
        ▼
FastAPI  ──►  Agente (bucle de tool use)  ──►  Claude
                    │   ▲                        │
                    │   └── tool_result ◄────────┘ tool_use
                    ▼
             Herramientas  ──►  SQLite (catálogo, pedidos,
                                 conversaciones, políticas)
```

1. Llega un mensaje (por `POST /chat` o por el webhook de WhatsApp).
2. El agente envía a Claude el historial de ese teléfono y cinco herramientas: `buscar_productos`, `crear_pedido`, `estado_pedido`, `consultar_politicas` y `escalar_a_asesor`.
3. Si Claude pide una herramienta, el backend la ejecuta contra la base de datos y le devuelve el resultado (`tool_result`). Se repite hasta que Claude responde con texto.
4. La respuesta vuelve al cliente.

### Decisiones de diseño
- **El modelo no inventa datos del negocio.** Precios, stock y estados salen siempre de las herramientas. El prompt lo exige y las herramientas son la única fuente.
- **Validación en el backend, no en el modelo.** `crear_pedido` revisa el stock y la existencia de cada sku, y escribe en una **transacción**: o se guarda todo el pedido o nada.
- **Los errores se le devuelven al modelo** con `is_error: true` (por ejemplo, "Stock insuficiente…") para que se lo explique al cliente y le ofrezca una alternativa, en lugar de romper la conversación.
- **El teléfono lo pone el canal, no el modelo.** Así ningún cliente puede ver pedidos ajenos pidiéndoselo al agente.
- **Confirmación explícita** antes de registrar un pedido.
- **`strict: true`** en las herramientas, para que los argumentos siempre cumplan el esquema.
- **Webhook:** responde 200 de inmediato y procesa en segundo plano (Meta reenvía el mensaje si tardas), verifica el token y la firma `X-Hub-Signature-256`.
- **Búsqueda tolerante:** "azucar", "arroces" o "arroz 5 kilos" encuentran el producto, sin importar tildes, plurales ni el orden.
- **RAG léxico:** `conocimiento/*.md` se divide por secciones y se busca con FTS5 y BM25. Con pocas páginas basta y no necesita otro servicio; con muchos documentos o consultas con sinónimos convendría sumar embeddings.
- **Historial persistente y de solo agregar:** se guarda en la base de datos y nunca se edita, para aprovechar la caché de prompts. La fecha va en cada mensaje, no en el prompt de sistema, para no invalidarla.
- **Sin pedidos duplicados ni sobreventa:** cada mensaje de WhatsApp se procesa una sola vez, cada cliente se atiende en orden y el stock se revisa dentro de la transacción (`BEGIN IMMEDIATE`).
- **Si falla la API,** el cliente recibe un aviso y lo que ya se registró queda en el historial.
- **Tope de 8 pasos** por mensaje para que el bucle nunca quede infinito.

## Correr el proyecto

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows  (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt

ant auth login                  # o define ANTHROPIC_API_KEY. CLI ant: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uvicorn app.main:app --reload
```

Abre http://localhost:8000 y prueba:
- "Hola, ¿a cuánto está el arroz de 5 kg?"
- "Quiero 3 arroces y 2 aceites"
- "Sí, a nombre de Bodega Rosita"
- "¿Cómo va mi pedido 1?"
- "¿Tienen atun?" (no hay stock: debe decirlo)
- "¿Reparten en Cayma y cuánto cuesta el envío?"
- "Quiero hacer un reclamo" (aparece en el panel como caso para un asesor)

El modelo se cambia con la variable `MODELO_CLAUDE` (por defecto `claude-opus-5-5`).

### Conectar WhatsApp (opcional)
1. Crea una app en Meta for Developers, agrega el producto WhatsApp y usa el número de prueba.
2. Define `WA_VERIFY_TOKEN` (inventado por ti), `WA_TOKEN`, `WA_PHONE_NUMBER_ID` y `WA_APP_SECRET`.
3. Expón tu servidor local con un túnel (ngrok o Cloudflare Tunnel) y registra `https://<tu-túnel>/webhook` como URL del webhook, suscrito a `messages`.

Al definir `WA_TOKEN`, el chat web y el panel se apagan (no tienen contraseña) y el webhook exige la firma de Meta. Para verlos igual, define `DEMO_WEB=1`.

## Pruebas

```bash
pytest -q
```

Las pruebas usan un cliente falso de la API: verifican el bucle de herramientas, los errores, el historial, la búsqueda, los pedidos simultáneos y el webhook **sin gastar tokens**. No miden la calidad de las respuestas del modelo.

## Siguientes pasos
- Evaluar las respuestas reales del modelo con un conjunto de conversaciones de prueba.
- Que el cliente pueda cancelar un pedido.
- PostgreSQL en lugar de SQLite y acceso con contraseña al panel.
- Desplegar en AWS (ECS Fargate o Lambda).

# flow.json

```json
{
  "title": "Qué pasa al puntuar una solicitud",
  "summary": "Una o dos frases.",
  "cards": [
    {"id": "run", "symbol": "runScoring", "file": "src/jury/service.ts", "group": "Tribunal", "note": "Por qué existe."},
    {"id": "routes", "file": "config/routes.yml", "ranges": [[10, 14]], "name": "routes.yml", "note": "Configuración, sin símbolo."}
  ],
  "edges": [
    {"from": "run", "to": "judge", "at": "ai.judge(", "label": "una por juez",
     "proof": [{"file": "src/ai/index.ts", "text": "mock ? s.mock : s.real"}]}
  ],
  "quiz": [
    {"q": "¿Qué pasa si falla un juez?", "options": ["…", "…", "…"], "answer": 1, "why": "…", "card": "run"},
    {"q": "¿Qué es verdad si…?", "options": ["…", "…", "…", "…"], "answer": [0, 2], "why": "…", "card": "run"},
    {"q": "Sale una nota repetida. Señala dónde mirarías.", "answer": "judge", "why": "…", "card": "judge"},
    {"q": "Explica por qué…", "points": ["Idea que debe salir", "Otra"], "why": "…", "card": "run"}
  ],
  "terms": [{"term": "idempotente", "means": "Que repetirlo no cambia el resultado. Aquí evita cobrar dos veces."}]
}
```

## cards (en el orden del recorrido)
- `id`: minúsculas, dígitos y guiones. `symbol`: el programa busca el código. `file`: si el nombre se repite.
- Sin símbolo (SQL, YAML, plantillas): `file` y `ranges`.
- Las funciones largas se pliegan solas y conservan las líneas de donde sale una flecha. `keep`: más líneas que conservar. `full: true`: no plegar.
- Opcionales: `name`, `group`, `note`, `warn`, `col` (columna fija), `changed` (líneas cambiadas; las pone `diff`).

## edges
- `at`: texto literal de la línea de donde sale. Si aparece varias veces, añade `line`.
- `label`: dos o tres palabras.
- `proof`: cita literal de un archivo del repo. Obligatoria cuando no hay llamada directa.
- `unsure: true`: no verificado; sale en gris.

El programa decide el color, no quien escribe el mapa:

| En la página | Significa |
|---|---|
| negro | la línea llama a esa función y no hay otro destino posible |
| negro a trazos | llamada real a una interfaz o clase base; la cita dice qué implementación responde |
| rojo continuo | no hay llamada directa comprobable; hay una cita que la apoya |
| rojo punteado | encaja, pero hay varios destinos posibles |
| gris | sin verificar |

El programa comprueba que la cita existe, no que demuestre el enlace. Eso lo tiene que juzgar quien traza.

## quiz

El tipo sale de la forma: `answer` número = una opción; lista = varias; id de tarjeta y sin `options` = señalar en el mapa; `points` = abierta, la persona escribe y luego marca qué dijo. Las opciones se barajan: no escribas "la primera" ni "todas las anteriores". `why` y `card` siempre.

## terms

`term` tal como aparece en una nota, una pregunta o el código: la página lo subraya y lo explica al tocarlo.

## `hash`

Lo escribe `stamp`; no lo pongas a mano. Si el código de la tarjeta cambia, `check` falla hasta releer la nota y volver a sellar.

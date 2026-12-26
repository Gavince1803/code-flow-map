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
    {"q": "¿Qué tocarías para añadir un juez?", "options": ["…", "…", "…"], "answer": 1, "why": "…", "card": "run"}
  ]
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
| rojo continuo | no hay llamada directa comprobable; hay una cita que la apoya |
| rojo discontinuo | encaja, pero hay varios destinos posibles |
| gris | sin verificar |

El programa comprueba que la cita existe, no que demuestre el enlace. Eso lo tiene que juzgar quien traza.

## `hash`

Lo escribe `stamp`; no lo pongas a mano. Si el código de la tarjeta cambia, `check` falla hasta releer la nota y volver a sellar.

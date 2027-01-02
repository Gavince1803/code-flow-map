# flow.json

```json
{
  "title": "Qué pasa al puntuar una solicitud",
  "summary": "Una o dos frases.",
  "example": "El caso concreto que sigue todo el recorrido, con valores.",
  "cards": [
    {"id": "run", "symbol": "runScoring", "file": "src/jury/service.ts", "group": "Tribunal", "does": "Qué hace, en llano.", "here": "Qué le pasa aquí al ejemplo.", "note": "Por qué existe."},
    {"id": "routes", "file": "config/routes.yml", "ranges": [[10, 14]], "name": "routes.yml", "does": "Dice qué dirección llama a qué función."}
  ],
  "edges": [
    {"from": "run", "to": "judge", "at": "ai.judge(", "label": "una por juez",
     "proof": [{"file": "src/ai/index.ts", "text": "mock ? s.mock : s.real"}]}
  ],
  "quiz": [
    {"q": "¿Qué pasa si falla un juez?", "options": ["…", "…", "…"], "answer": 1, "why": "…", "card": "run",
     "proof": [{"file": "src/jury/service.ts", "text": "if (!verdict) continue;"}]},
    {"q": "¿Qué es verdad si…?", "options": ["…", "…", "…", "…"], "answer": [0, 2], "why": "…", "card": "run", "proof": […]},
    {"q": "Sale una nota repetida. Señala dónde mirarías.", "answer": "judge", "why": "…", "card": "judge", "proof": […]},
    {"q": "Explica por qué…", "points": ["Idea que debe salir", "Otra"], "why": "…", "card": "run", "proof": […]}
  ],
  "terms": [{"term": "idempotente", "means": "Que repetirlo no cambia el resultado. Aquí evita cobrar dos veces."}]
}
```

## cards (en el orden del recorrido)
- `id`: minúsculas, dígitos y guiones. `symbol`: el programa busca el código. `file`: si el nombre se repite.
- Sin símbolo (SQL, YAML, plantillas): `file` y `ranges`.
- Las funciones largas se pliegan solas y conservan las líneas de donde sale una flecha. `keep`: más líneas que conservar. `full: true`: no plegar.
- `does`: qué hace la pieza, en llano. `here`: qué le pasa al `example` del flujo en esta tarjeta. `note`: por qué existe o qué sorprende.
- Opcionales: `name`, `group`, `here`, `note`, `warn`, `col` (columna fija). `does` es obligatorio en las tarjetas que tengan preguntas.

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

El tipo sale de la forma: `answer` número = una opción; lista = varias; id de tarjeta y sin `options` = señalar en el mapa; `points` = abierta, la persona escribe y luego marca qué dijo. Las opciones se barajan: no escribas "la primera" ni "todas las anteriores". `why`, `card` y `proof` siempre. `proof` es la línea literal del repo que demuestra la respuesta, como en las flechas: si no existe, `build` falla, y la página la enseña al contestar. Cópiala entera; una palabra suelta no vale.

## index.json (la portada)

```json
{
  "title": "Nombre del proyecto",
  "about": "Qué es y para quién, en una o dos frases.",
  "features": [
    {"group": "Cobrar", "name": "Pagar un pedido", "does": "Qué pasa al pulsar pagar.", "map": "pagar.json"},
    {"group": "Cobrar", "name": "Devolver un pago", "does": "Qué pasa al pedir la devolución."}
  ],
  "unseen": ["Las tareas programadas de la carpeta jobs/", "La app móvil"]
}
```

`unseen` es lo que no has mirado o no sabes dónde encaja; sale al final de la portada, junto al aviso de que la lista puede estar incompleta.

Se pasa a `build` junto con los mapas: `build index.json pagar.json --out mapa.html`. Las que tienen `map` se abren desde la portada y muestran cuántas tarjetas lleva entendidas quien lee; las demás salen como «sin mapa todavía», con un botón que copia la petición. Con `map`, el archivo tiene que estar entre los que se pasan.

## terms

`term` tal como aparece en una explicación, una pregunta o el código. La página lo explica abierto en la primera tarjeta donde sale y, en el resto, lo subraya y lo explica al tocarlo.

## `hash`

Lo escribe `stamp`; no lo pongas a mano. Si el código de la tarjeta cambia, `check` falla hasta releer lo escrito (`does`, `here`, `note`) y volver a sellar.

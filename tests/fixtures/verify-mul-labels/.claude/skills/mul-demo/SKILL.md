---
name: mul-demo
description: Fixture with a label service that omits mul.
---

```sparql
SELECT ?item ?label WHERE {
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}
```

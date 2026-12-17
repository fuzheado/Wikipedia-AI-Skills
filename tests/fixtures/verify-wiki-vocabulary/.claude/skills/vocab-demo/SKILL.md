---
name: vocab-demo
description: Fixture with an invented language code.
---

```sparql
SELECT ?item WHERE {
  SERVICE wikibase:label { bd:serviceParam wikibase:language "qzx". }
}
```

"""Evidence cache: reuses ranked passages and facts, never the final wording.

The key contains the workspace index version, which changes in the same transaction that makes a document Ready,
so an older entry can no longer be addressed. Access is checked before the cache is consulted."""
import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from .. import config
from .embed import MODEL_NAME


class EvidenceCache:
    def __init__(self):
        self.d, self.lock = OrderedDict(), threading.Lock()
        self.hits = self.misses = 0

    @staticmethod
    def key(firm, client, doc, question, index_version):
        q = re.sub(r"\s+", " ", question.strip().lower())
        raw = json.dumps([str(firm), str(client), str(doc or ""), q, index_version, MODEL_NAME, config.SEARCH_CONFIG])
        return str(client), hashlib.sha256(raw.encode()).hexdigest()

    def get(self, key):
        with self.lock:
            e = self.d.get(key)
            if e and time.time() - e["at"] <= config.CACHE_TTL:
                self.d.move_to_end(key)
                self.hits += 1
                return e
            self.d.pop(key, None)
            self.misses += 1
            return None

    def put(self, key, value):
        with self.lock:
            e = {"at": time.time(), "value": value}
            self.d[key] = e
            same = [k for k in self.d if k[0] == key[0]]
            for k in same[:-config.CACHE_MAX_PER_CLIENT]:
                del self.d[k]
            while len(self.d) > config.CACHE_MAX:
                self.d.popitem(last=False)
            return e


cache = EvidenceCache()

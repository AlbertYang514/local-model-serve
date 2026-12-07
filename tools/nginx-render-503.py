#!/usr/bin/env python3
# Helper kept from the nginx edit that added the JSON 503 handler.
# It is not used by the service; kept because it documents the exact edit.
import io
p = "/tmp/vhost.new"
s = open(p, encoding="utf-8").read()
start = s.find("    location = /__model_unavailable {")
end = s.find("}\n", s.find("return 503", start)) + 2
q = chr(39)   # single quote for nginx
body = (
    "    location = /__model_unavailable {\n"
    "        internal;\n"
    "        default_type application/json;\n"
    "        return 503 " + q
    + '{"error":{"message":"model not running - start it with model start","type":"service_unavailable","code":503}}'
    + q + ";\n"
    "    }\n"
)
s = s[:start] + body + s[end:]
open(p, "w", encoding="utf-8").write(s)
i = s.find("location = /__model_unavailable")
print(s[i - 4:i + 340])

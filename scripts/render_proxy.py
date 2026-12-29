"""Render one server-context Nginx include for an existing pair of virtual hosts."""
import argparse
from ipaddress import IPv4Address, IPv4Network
import re


def render(prefix, domain, ip, network, project, author=False, admin=False):
    if not re.fullmatch(r"/(?:[a-zA-Z0-9_-]+/)+", prefix):
        raise ValueError("需要带首尾斜杠的非根前缀")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", domain):
        raise ValueError("需要合法的 HTTPS 域名")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        raise ValueError("项目名称不合法")
    ip, network = IPv4Address(ip), IPv4Network(network)
    if network.prefixlen == 0:
        raise ValueError("须指定受信来源网段")
    # Each exact location is independent. Rewrite-phase returns must not bypass
    # the access phase, including the redirect for a missing trailing slash.
    guard = f'''    if ($server_name !~ "^(?:{re.escape(domain)}|{re.escape(str(ip))})$") {{ return 404; }}
    if ($host != $server_name) {{ return 404; }}
    set $ack_endpoint "$scheme:$server_name";
    if ($ack_endpoint !~ "^(?:https:{re.escape(domain)}|http:{re.escape(str(ip))})$") {{ return 404; }}
    allow {network};
    deny all;'''
    readonly = guard + '''
    if ($http_authorization != "") { return 403; }
    limit_except GET { deny all; }'''
    redirect = "ack_redirect_" + project.replace("-", "_")
    blocks = [f'''location = {prefix[:-1]} {{
{readonly}
    root /dev/null;
    try_files /index.html @{redirect};
}}
location @{redirect} {{
    return 308 {prefix}$is_args$args;
}}''', f'''location = {prefix}LICENSE {{
{readonly}
    alias /etc/nginx/snippets/api-contract-kit.LICENSE;
    default_type text/plain;
    add_header Cache-Control no-store always;
    add_header X-Content-Type-Options nosniff always;
}}''']
    routes = [(f"^~ {prefix}", "site", 8081)]
    if author or admin:
        routes.append((f"= {prefix}api/v1/me", "registry", 8080))
    if author:
        routes.extend((f"{match} {prefix}api/v1/{path}", "registry", 8080)
                      for match, path in (("=", "profiles"), ("^~", "profiles/"), ("^~", "operations/")))
    if admin:
        routes.append((f"^~ {prefix}api/v1/admin/", "registry", 8080))
    for location, service, port in routes:
        access = readonly if service == "site" else guard + '''
    if ($scheme != https) { return 403; }
    client_max_body_size 2m;
    proxy_request_buffering off;
    proxy_buffering off;'''
        auth = '""' if service == "site" else "$http_authorization"
        blocks.append(f'''location {location} {{
{access}
    resolver 127.0.0.11 valid=10s ipv6=off;
    set $ack_upstream http://{project}-{service}-1:{port};
    proxy_set_header Host $host;
    proxy_set_header Cookie "";
    proxy_set_header Authorization {auth};
    proxy_set_header Connection "";
    proxy_http_version 1.1;
    proxy_cache off;
    proxy_intercept_errors off;
    proxy_connect_timeout 3s;
    proxy_read_timeout 60s;
    proxy_pass $ack_upstream;
}}''')
    return "\n\n".join(blocks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", default="/mirror/")
    parser.add_argument("--domain", required=True)
    parser.add_argument("--ip", required=True)
    parser.add_argument("--network", required=True)
    parser.add_argument("--project", default="api-contract-kit")
    parser.add_argument("--author", action="store_true")
    parser.add_argument("--admin", action="store_true")
    try:
        print(render(**vars(parser.parse_args())))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

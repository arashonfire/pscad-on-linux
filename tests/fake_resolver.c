/*
 * A stand-in for the C library's resolver, for tests/shim.py.
 *
 * Preloaded *after* pscad_shim.so, so that the shim's dlsym(RTLD_NEXT, ...)
 * lands here instead of in libc.  That makes the machine's host name and what
 * its names resolve to whatever the test says, independent of the host's
 * /etc/hosts, DNS and search domains.
 *
 *   FAKE_HOSTNAME  what gethostname() reports            (default pscadbox)
 *   FAKE_ADDR      the IPv4 address every name maps to   (default 127.0.1.1)
 *   FAKE_DOMAIN    appended to short names to give the canonical name
 *                                                        (default corp.example)
 *
 * Only names starting with "pscadbox" or "otherhost" resolve; everything else
 * is EAI_NONAME / HOST_NOT_FOUND.  Like glibc, getaddrinfo() fills in
 * ai_canonname only when AI_CANONNAME is asked for.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <netdb.h>
#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>

static const char *env_or(const char *name, const char *fallback)
{
    const char *v = getenv(name);
    return v && *v ? v : fallback;
}

static int known(const char *node)
{
    return node && (!strncmp(node, "pscadbox", 8) || !strncmp(node, "otherhost", 9));
}

static void canonical(const char *node, char *out, size_t len)
{
    if (strchr(node, '.')) snprintf(out, len, "%s", node);
    else snprintf(out, len, "%s.%s", node, env_or("FAKE_DOMAIN", "corp.example"));
}

int gethostname(char *buf, size_t len)
{
    const char *h = env_or("FAKE_HOSTNAME", "pscadbox");
    if (strlen(h) + 1 > len) { errno = ENAMETOOLONG; return -1; }
    strcpy(buf, h);
    return 0;
}

int getaddrinfo(const char *node, const char *service,
                const struct addrinfo *hints, struct addrinfo **res)
{
    struct addrinfo *ai;
    struct sockaddr_in *sin;
    char name[256];

    (void)service;
    if (!known(node)) return EAI_NONAME;
    if (hints && hints->ai_family != AF_UNSPEC && hints->ai_family != AF_INET)
        return EAI_FAMILY;

    ai = calloc(1, sizeof(*ai));
    sin = calloc(1, sizeof(*sin));
    if (!ai || !sin) { free(ai); free(sin); return EAI_MEMORY; }
    sin->sin_family = AF_INET;
    inet_pton(AF_INET, env_or("FAKE_ADDR", "127.0.1.1"), &sin->sin_addr);
    ai->ai_family = AF_INET;
    ai->ai_socktype = hints && hints->ai_socktype ? hints->ai_socktype : SOCK_STREAM;
    ai->ai_protocol = hints ? hints->ai_protocol : 0;
    ai->ai_addrlen = sizeof(*sin);
    ai->ai_addr = (struct sockaddr *)sin;
    if (hints && (hints->ai_flags & AI_CANONNAME))
    {
        canonical(node, name, sizeof(name));
        ai->ai_canonname = strdup(name);
    }
    *res = ai;
    return 0;
}

void freeaddrinfo(struct addrinfo *ai)
{
    while (ai)
    {
        struct addrinfo *next = ai->ai_next;
        free(ai->ai_canonname);
        free(ai->ai_addr);
        free(ai);
        ai = next;
    }
}

/* The hostent lives entirely in the caller's buffer, as glibc's does. */
static int fill_hostent(const char *name, struct hostent *ret, char *buf,
                        size_t buflen, struct hostent **result, int *h_errnop)
{
    struct layout { char *aliases[1]; char *addrs[2]; struct in_addr addr; char name[256]; } *l;

    size_t pad = (size_t)(-(uintptr_t)buf & (sizeof(void *) - 1));

    *result = NULL;
    if (!known(name)) { if (h_errnop) *h_errnop = HOST_NOT_FOUND; return 0; }
    if (buflen < pad + sizeof(*l)) return ERANGE;
    l = (struct layout *)(void *)(buf + pad);
    memset(l, 0, sizeof(*l));
    canonical(name, l->name, sizeof(l->name));
    inet_pton(AF_INET, env_or("FAKE_ADDR", "127.0.1.1"), &l->addr);
    l->addrs[0] = (char *)&l->addr;
    ret->h_name = l->name;
    ret->h_aliases = l->aliases;
    ret->h_addrtype = AF_INET;
    ret->h_length = sizeof(struct in_addr);
    ret->h_addr_list = l->addrs;
    *result = ret;
    return 0;
}

int gethostbyname_r(const char *name, struct hostent *ret, char *buf,
                    size_t buflen, struct hostent **result, int *h_errnop)
{
    return fill_hostent(name, ret, buf, buflen, result, h_errnop);
}

int gethostbyname2_r(const char *name, int af, struct hostent *ret, char *buf,
                     size_t buflen, struct hostent **result, int *h_errnop)
{
    if (af != AF_INET) { *result = NULL; if (h_errnop) *h_errnop = HOST_NOT_FOUND; return 0; }
    return fill_hostent(name, ret, buf, buflen, result, h_errnop);
}

struct hostent *gethostbyname(const char *name)
{
    static struct hostent he;
    static char buf[512];
    struct hostent *result;
    int err;

    fill_hostent(name, &he, buf, sizeof(buf), &result, &err);
    if (!result) h_errno = err;
    return result;
}

struct hostent *gethostbyname2(const char *name, int af)
{
    if (af != AF_INET) { h_errno = HOST_NOT_FOUND; return NULL; }
    return gethostbyname(name);
}

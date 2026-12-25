/* RetroWiki v0.2, ISO C90 plus traditional Unix/POSIX socket facilities. */
#define _POSIX_C_SOURCE 200112L
#define _DEFAULT_SOURCE
#include <sys/types.h>
#include <sys/socket.h>
#include <sys/ioctl.h>
#include <netinet/in.h>
#include <netdb.h>
#include <unistd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include <errno.h>
#include <signal.h>
#include <locale.h>

#define MAX_REQUEST 8192
#define MAX_RESPONSE (32UL * 1024UL * 1024UL)
#define DEFAULT_PORT 8086

static void usage(FILE *out)
{
    fputs("Usage: wiki [options] article [words...]\n"
          "  -s, --search       full-text search\n"
          "  -T, --titles       title suggestions\n"
          "  -S, --summary      introductory paragraphs\n"
          "  -t, --contents     section headings\n"
          "  -e, --section NAME display a section\n"
          "  -r, --random       random article\n"
          "  --path             lookup by archive path\n"
          , out);
    fputs("  -h, --host HOST    server (WIKI_HOST, default localhost)\n"
          "  -p, --port PORT    server port (WIKI_PORT, default 8086)\n"
          "  -w, --width COLS   override wrap width (0 = unwrapped)\n"
          "  --ascii / --utf8   override encoding detection\n"
          "  --plain / --color  override formatting detection\n"
          "  --theme NAME       auto, dark, light, classic (WIKI_THEME)\n"
          "  --no-pager         write directly to stdout\n"
          "  --help             this help\n"
          "  --                 end options\n", out);
}

static int equal(const char *a, const char *b)
{
    return strcmp(a, b) == 0;
}

/* The server owns palette definitions; the wire style is negotiated here. */
static const char *theme_style(const char *name)
{
    if (!name || !*name || equal(name, "auto")) return "ANSI";
    if (equal(name, "dark") || equal(name, "white-on-black")) return "ANSI-DARK";
    if (equal(name, "light") || equal(name, "black-on-white")) return "ANSI-LIGHT";
    if (equal(name, "classic")) return "ANSI-CLASSIC";
    return NULL;
}

static int parse_number(const char *s, int *result)
{
    char *end;
    long n;
    errno = 0;
    n = strtol(s, &end, 10);
    if (errno || end == s || *end || n < 0 || n > 65535)
        return 0;
    *result = (int)n;
    return 1;
}

static int utf8_locale(void)
{
    const char *s, *p;
    char tmp[128];
    size_t i;
    s = setlocale(LC_CTYPE, "");
    if (!s) return 0;
    for (i = 0; i < sizeof(tmp) - 1 && s[i]; ++i)
        tmp[i] = (char)tolower((unsigned char)s[i]);
    tmp[i] = '\0';
    p = strstr(tmp, "utf-8");
    return p != NULL || strstr(tmp, "utf8") != NULL;
}

static int terminal_width(void)
{
    struct winsize ws;
    const char *s;
    int n;
    if (ioctl(STDOUT_FILENO, TIOCGWINSZ, &ws) == 0 && ws.ws_col)
        return ws.ws_col < 10 ? 10 : ws.ws_col > 512 ? 512 : ws.ws_col;
    s = getenv("COLUMNS");
    if (s && parse_number(s, &n) && n >= 10 && n <= 512)
        return n;
    return 80;
}

static int safe_field(const char *s)
{
    while (*s) {
        if ((unsigned char)*s < 32 || *s == 127)
            return 0;
        ++s;
    }
    return 1;
}

static int connect_server(const char *host, int port)
{
    struct hostent *he;
    struct sockaddr_in addr;
    int fd;
    char **ip;
    he = gethostbyname(host);
    if (!he || he->h_addrtype != AF_INET ||
        he->h_length != (int)sizeof(addr.sin_addr)) {
        fprintf(stderr, "wiki: cannot resolve IPv4 host %s\n", host);
        return -1;
    }
    for (ip = he->h_addr_list; *ip; ++ip) {
        fd = socket(AF_INET, SOCK_STREAM, 0);
        if (fd < 0) break;
        memset(&addr, 0, sizeof(addr));
        addr.sin_family = AF_INET;
        addr.sin_port = htons((unsigned short)port);
        memcpy(&addr.sin_addr, *ip, sizeof(addr.sin_addr));
        if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0)
            return fd;
        close(fd);
    }
    fprintf(stderr, "wiki: cannot connect to %s:%d: %s\n",
            host, port, strerror(errno));
    return -1;
}

static int send_all(int fd, const char *buf, size_t len)
{
    ssize_t n;
    while (len) {
        n = write(fd, buf, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 0;
        buf += n;
        len -= (size_t)n;
    }
    return 1;
}

int main(int argc, char **argv)
{
    const char *host, *s, *mode, *section, *pager, *term, *theme, *style;
    char query[MAX_REQUEST], request[MAX_REQUEST], header[80], buf[4096];
    int port, width, ascii, color, no_pager, tty, i, options, fd, err, paging;
    int status, use_pager, write_error;
    size_t used, len, n, want;
    unsigned long remaining;
    char *end;
    FILE *in, *out;

    host = getenv("WIKI_HOST");
    if (!host || !*host) host = "localhost";
    port = DEFAULT_PORT;
    s = getenv("WIKI_PORT");
    if (s && (!parse_number(s, &port) || port == 0)) {
        fputs("wiki: invalid WIKI_PORT\n", stderr);
        return 2;
    }
    theme = getenv("WIKI_THEME");
    tty = isatty(STDOUT_FILENO);
    term = getenv("TERM");
    ascii = !utf8_locale();
    /* Unknown/legacy terminals get plain text automatically. */
    color = tty && term && (strstr(term, "xterm") || strstr(term, "ansi") ||
            strstr(term, "linux") || strstr(term, "screen") ||
            strstr(term, "tmux") || strstr(term, "rxvt") ||
            strstr(term, "vt100") || strstr(term, "vt220") ||
            strstr(term, "alacritty") || strstr(term, "kitty"));
    if (getenv("NO_COLOR")) color = 0;
    width = tty ? terminal_width() : 0;
    no_pager = 0;
    mode = "GET";
    section = "";
    used = 0;
    query[0] = '\0';
    options = 1;
    for (i = 1; i < argc; ++i) {
        s = argv[i];
        if (options && equal(s, "--")) { options = 0; continue; }
        if (options && s[0] == '-' && s[1]) {
            if (equal(s, "--help")) { usage(stdout); return 0; }
            else if (equal(s, "-s") || equal(s, "--search")) mode = "SEARCH";
            else if (equal(s, "-T") || equal(s, "--titles")) mode = "TITLES";
            else if (equal(s, "-S") || equal(s, "--summary")) mode = "SUMMARY";
            else if (equal(s, "-t") || equal(s, "--contents")) mode = "CONTENTS";
            else if (equal(s, "-r") || equal(s, "--random")) mode = "RANDOM";
            else if (equal(s, "--path")) mode = "PATH";
            else if (equal(s, "--ascii")) ascii = 1;
            else if (equal(s, "--utf8")) ascii = 0;
            else if (equal(s, "--plain")) color = 0;
            else if (equal(s, "--color")) color = 1;
            else if (equal(s, "--theme")) {
                if (++i == argc) goto bad_args;
                theme = argv[i];
            }
            else if (equal(s, "--no-pager")) no_pager = 1;
            else if (equal(s, "-h") || equal(s, "--host")) {
                if (++i == argc) goto bad_args;
                host = argv[i];
            } else if (equal(s, "-p") || equal(s, "--port")) {
                if (++i == argc || !parse_number(argv[i], &port) || !port)
                    goto bad_args;
            } else if (equal(s, "-w") || equal(s, "--width")) {
                if (++i == argc || !parse_number(argv[i], &width) ||
                    width > 512 || (width && width < 10)) goto bad_args;
            } else if (equal(s, "-e") || equal(s, "--section")) {
                if (++i == argc) goto bad_args;
                mode = "SECTION";
                section = argv[i];
            } else goto bad_args;
        } else {
            len = strlen(s);
            if (used + len + 2 >= sizeof(query)) goto bad_args;
            if (used) query[used++] = ' ';
            memcpy(query + used, s, len + 1);
            used += len;
        }
    }
    if ((!used && !equal(mode, "RANDOM")) ||
        (used && equal(mode, "RANDOM")) ||
        (equal(mode, "SECTION") && !*section) ||
        !safe_field(query) || !safe_field(section) ||
        strlen(query) + strlen(section) + 80 >= sizeof(request))
        goto bad_args;
    style = theme_style(theme);
    if (!style) {
        fputs("wiki: unknown theme; use auto, dark, light or classic\n", stderr);
        return 2;
    }
    sprintf(request, "WIKI/1\t%s\t%s\t%s\t%d\t",
            mode, ascii ? "ASCII" : "UTF8", color ? style : "PLAIN", width);
    strcat(request, section);
    strcat(request, "\t");
    strcat(request, query);
    strcat(request, "\n");
    signal(SIGPIPE, SIG_IGN);
    fd = connect_server(host, port);
    if (fd < 0) return 1;
    if (!send_all(fd, request, strlen(request))) {
        perror("wiki: send"); close(fd); return 1;
    }
    in = fdopen(fd, "r");
    if (!in) { close(fd); perror("wiki: fdopen"); return 1; }
    if (!fgets(header, sizeof(header), in)) goto protocol_error;
    if (!strncmp(header, "OK ", 3)) { err = 0; s = header + 3; }
    else if (!strncmp(header, "ERR ", 4)) { err = 1; s = header + 4; }
    else goto protocol_error;
    errno = 0;
    remaining = strtoul(s, &end, 10);
    if (errno || end == s || *end != '\n' || remaining > MAX_RESPONSE)
        goto protocol_error;

    pager = getenv("WIKI_PAGER");
    if (!pager) pager = getenv("PAGER");
    if (!pager) pager = color ?
        "if command -v less >/dev/null 2>&1; then exec less -R; else exec more; fi" :
        "if command -v less >/dev/null 2>&1; then exec less; else exec more; fi";
    if (color && equal(pager, "less")) pager = "less -R";
    use_pager = tty && !err && !no_pager && *pager;
    out = err ? stderr : stdout;
    paging = 0;
    if (use_pager) {
        out = popen(pager, "w");
        if (out) paging = 1;
        else out = stdout;
    }
    write_error = 0;
    while (remaining) {
        want = remaining < sizeof(buf) ? (size_t)remaining : sizeof(buf);
        n = fread(buf, 1, want, in);
        if (!n) break;
        remaining -= (unsigned long)n;
        if (fwrite(buf, 1, n, out) != n || fflush(out) == EOF) {
            write_error = 1;
            break;
        }
    }
    fclose(in);
    status = paging ? pclose(out) : 0;
    /* Early pager exit or a downstream grep/head closing the pipe is normal. */
    if (write_error) return (paging || errno == EPIPE) ? 0 : 1;
    if (remaining) {
        fputs("wiki: truncated response\n", stderr);
        return 1;
    }
    return err || status != 0 ? 1 : 0;

protocol_error:
    fclose(in);
    fputs("wiki: invalid server response\n", stderr);
    return 1;
bad_args:
    usage(stderr);
    return 2;
}

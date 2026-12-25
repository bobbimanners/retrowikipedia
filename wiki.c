/* RetroWiki v0.8.1, ISO C90 plus traditional Unix/POSIX socket facilities. */
#define _POSIX_C_SOURCE 200112L
#define _XOPEN_SOURCE 600
#define _DEFAULT_SOURCE
#define _BSD_SOURCE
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
#include <wchar.h>
#include <termios.h>
#include <sys/select.h>
#include <sys/wait.h>
#include <fcntl.h>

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
          , out);
    fputs("  --mouse / --no-mouse  override mouse tracking detection\n"
          "  --viewer PROGRAM    external image viewer (WIKI_VIEWER)\n"
          "  --image-size WxH    max bitmap dimensions (default 320x240)\n"
          "  --image-depth N     BMP depth: 4 or 8 (default 8)\n"
          "  --no-pager         write directly to stdout (no links)\n"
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

/* The interactive protocol is optional: ordinary requests retain v0.1/0.2
 * streaming semantics. The native pager holds only one article at a time. */
#define MAX_LINKS 4096
#define PAGER_LIMIT (8UL * 1024UL * 1024UL)
#define HISTORY_LIMIT 64

struct Link { char *path, *label; };
struct Page {
    char *data, *canonical;
    char **lines;
    struct Link *links, *sections;
    size_t count, nlinks, nsections;
};
struct Nav {
    const char *mode;
    char *query, *section;
    size_t top;
    int width;
};
struct Client {
    const char *host, *style;
    int port, ascii, width, fixed_width, mouse;
    const char *viewer;
    int image_width, image_height, image_depth;
};

static FILE *open_response(struct Client *c, const char *mode,
                           const char *query, const char *section, int browse,
                           unsigned long *remaining, int *err)
{
    char request[MAX_REQUEST], header[80], *end;
    const char *s, *format;
    int fd;
    FILE *in;
    if (strlen(query) + strlen(section) + 100 >= sizeof(request) ||
            !safe_field(query) || !safe_field(section))
        return NULL;
    format = c->style;
    if (equal(mode, "IMAGE") && c->ascii) format = "PLAIN";
    sprintf(request, "WIKI/1\t%s\t%s\t%s%s\t%d\t", mode,
            c->ascii ? "ASCII" : "UTF8", format,
            browse ? "+LINKS+NAV" : "", c->width);
    strcat(request, section); strcat(request, "\t");
    strcat(request, query); strcat(request, "\n");
    fd = connect_server(c->host, c->port);
    if (fd < 0) return NULL;
    if (!send_all(fd, request, strlen(request))) {
        close(fd); return NULL;
    }
    in = fdopen(fd, "r");
    if (!in) { close(fd); return NULL; }
    if (!fgets(header, sizeof(header), in)) goto bad;
    if (!strncmp(header, "OK ", 3)) { *err = 0; s = header + 3; }
    else if (!strncmp(header, "ERR ", 4)) { *err = 1; s = header + 4; }
    else goto bad;
    errno = 0;
    *remaining = strtoul(s, &end, 10);
    if (errno || end == s || *end != '\n' || *remaining > MAX_RESPONSE)
        goto bad;
    return in;
bad:
    fclose(in);
    return NULL;
}

static int stream_article(struct Client *c, const char *mode,
                          const char *query, const char *section)
{
    unsigned long remaining;
    int err;
    char buf[4096];
    size_t n, want;
    FILE *in, *out;
    in = open_response(c, mode, query, section, 0, &remaining, &err);
    if (!in) { fputs("wiki: request failed\n", stderr); return 1; }
    out = err ? stderr : stdout;
    while (remaining) {
        want = remaining < sizeof(buf) ? (size_t)remaining : sizeof(buf);
        n = fread(buf, 1, want, in);
        if (!n) break;
        remaining -= (unsigned long)n;
        if (fwrite(buf, 1, n, out) != n || fflush(out) == EOF) {
            err = errno == EPIPE ? 0 : 1;
            fclose(in);
            return err;
        }
    }
    fclose(in);
    if (remaining) { fputs("wiki: truncated response\n", stderr); return 1; }
    return err;
}

static void free_page(struct Page *p)
{
    free(p->data); free(p->lines); free(p->links); free(p->sections);
    memset(p, 0, sizeof(*p));
}

static char *take_line(char **p)
{
    char *start, *end;
    start = *p;
    if (!start || !*start) return NULL;
    end = strchr(start, '\n');
    if (end) { *end = '\0'; *p = end + 1; }
    else *p = start + strlen(start);
    return start;
}

static int fetch_page(struct Client *c, struct Nav *nav, struct Page *page,
                      char *message, size_t msgsize)
{
    unsigned long total;
    FILE *in;
    int err, count;
    char *p, *line, *tab, *scan;
    size_t i, nlines;
    struct Page next;
    memset(&next, 0, sizeof(next));
    in = open_response(c, nav->mode, nav->query, nav->section, 1, &total, &err);
    if (!in) {
        strncpy(message, "Network or protocol error", msgsize - 1);
        return 0;
    }
    if (err) {
        i = total < msgsize - 1 ? (size_t)total : msgsize - 1;
        i = fread(message, 1, i, in); message[i] = '\0';
        fclose(in);
        for (i = 0; message[i]; ++i)
            if ((unsigned char)message[i] < 32) message[i] = ' ';
        return 0;
    }
    if (total > PAGER_LIMIT) {
        fclose(in);
        strncpy(message, "Article too large for pager; use --no-pager", msgsize - 1);
        return 0;
    }
    next.data = (char *)malloc((size_t)total + 1);
    if (!next.data) { fclose(in); goto bad; }
    i = fread(next.data, 1, (size_t)total, in);
    fclose(in);
    if (i != total || memchr(next.data, '\0', i)) goto bad;
    next.data[i] = '\0';
    p = next.data;
    line = take_line(&p);
    if (!line || strncmp(line, "PAGE\t", 5)) goto bad;
    next.canonical = line + 5;
    if (!safe_field(next.canonical)) goto bad;
    line = take_line(&p);
    if (!line || strncmp(line, "LINKS\t", 6) ||
            !parse_number(line + 6, &count) || count > MAX_LINKS) goto bad;
    next.nlinks = (size_t)count;
    if (count) {
        next.links = (struct Link *)calloc((size_t)count, sizeof(*next.links));
        if (!next.links) goto bad;
    }
    for (i = 0; i < next.nlinks; ++i) {
        line = take_line(&p);
        if (!line || !(tab = strchr(line, '\t'))) goto bad;
        *tab++ = '\0';
        if (!*line || !safe_field(line) || !safe_field(tab)) goto bad;
        next.links[i].path = line; next.links[i].label = tab;
    }
    if (!strncmp(p, "SECTIONS\t", 9)) {
        line = take_line(&p);
        if (!parse_number(line + 9, &count) || count > MAX_LINKS) goto bad;
        next.nsections = (size_t)count;
        if (count) {
            next.sections = (struct Link *)calloc((size_t)count, sizeof(*next.sections));
            if (!next.sections) goto bad;
        }
        for (i = 0; i < next.nsections; ++i) {
            line = take_line(&p);
            if (!line || !(tab = strchr(line, '\t'))) goto bad;
            *tab++ = '\0';
            if (!parse_number(line, &count) || !safe_field(tab)) goto bad;
            next.sections[i].path = line; next.sections[i].label = tab;
        }
    }
    nlines = 1;
    for (scan = p; *scan; ++scan)
        if (*scan == '\n') ++nlines;
    next.lines = (char **)calloc(nlines, sizeof(*next.lines));
    if (!next.lines) goto bad;
    while ((line = take_line(&p)) != NULL) next.lines[next.count++] = line;
    free_page(page);
    *page = next;
    /* Preserve the approximate reading position after reflow, including
     * entries revisited after a terminal resize. */
    count = c->width > 112 ? 112 : c->width;
    if (nav->width > 0 && count > 0 && nav->width != count)
        nav->top = nav->top * (size_t)nav->width / (size_t)count;
    nav->width = count;
    message[0] = '\0';
    return 1;
bad:
    free_page(&next);
    strncpy(message, "Invalid response or out of memory (v0.7 server required)",
            msgsize - 1);
    return 0;
}

static char *copy_string(const char *s)
{
    char *p;
    p = (char *)malloc(strlen(s) + 1);
    if (p) strcpy(p, s);
    return p;
}

static int nav_init(struct Nav *n, const char *mode, const char *query,
                    const char *section)
{
    memset(n, 0, sizeof(*n));
    n->mode = mode;
    n->query = copy_string(query);
    n->section = copy_string(section);
    if (!n->query || !n->section) {
        free(n->query); free(n->section); return 0;
    }
    return 1;
}

static void nav_free(struct Nav *n)
{
    free(n->query); free(n->section);
}

static void canonicalize(struct Nav *n, const struct Page *p)
{
    char *q;
    if (*p->canonical && (equal(n->mode, "RANDOM") ||
                          equal(n->mode, "GET") || equal(n->mode, "PATH"))) {
        q = copy_string(p->canonical);
        if (q) { free(n->query); n->query = q; n->mode = "PATH"; }
    }
}

static struct termios saved_term;
static int active_term, alt_screen, active_mouse;
static int mouse_x, mouse_y;
static volatile sig_atomic_t stop_pager, resize_pager;

static void finish_term(void)
{
    if (!active_term) return;
    tcsetattr(STDIN_FILENO, TCSANOW, &saved_term);
    if (active_mouse) fputs("\033[?1006l\033[?1000l", stdout);
    active_mouse = 0;
    fputs("\033[0m\033[?25h", stdout);
    if (alt_screen) fputs("\033[?1049l", stdout);
    else fputs("\033[H\033[2J", stdout);
    fflush(stdout);
    active_term = 0;
}

static void pager_signal(int signum)
{
    if (signum == SIGWINCH) resize_pager = 1;
    else stop_pager = 1;
}

static int start_term(const char *term, int mouse)
{
    struct termios raw;
    struct sigaction sa;
    if (tcgetattr(STDIN_FILENO, &saved_term)) return 0;
    raw = saved_term;
    raw.c_lflag &= ~(ICANON | ECHO);
    raw.c_iflag &= ~(IXON | ICRNL);
    raw.c_cc[VMIN] = 1; raw.c_cc[VTIME] = 0;
#ifdef _POSIX_VDISABLE
#ifdef VSUSP
    raw.c_cc[VSUSP] = _POSIX_VDISABLE;
#endif
#endif
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = pager_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGWINCH, &sa, NULL); sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL); sigaction(SIGHUP, &sa, NULL);
    sigaction(SIGQUIT, &sa, NULL);
    if (tcsetattr(STDIN_FILENO, TCSANOW, &raw)) return 0;
    active_term = 1;
    atexit(finish_term);
    alt_screen = term && (strstr(term, "xterm") || strstr(term, "screen") ||
                         strstr(term, "tmux") || strstr(term, "rxvt"));
    if (alt_screen) fputs("\033[?1049h", stdout);
    active_mouse = mouse;
    if (active_mouse) fputs("\033[?1000h\033[?1006h", stdout);
    fputs("\033[?25l", stdout);
    return 1;
}

static int terminal_height(void)
{
    struct winsize ws;
    const char *s;
    int n;
    if (ioctl(STDOUT_FILENO, TIOCGWINSZ, &ws) == 0 && ws.ws_row)
        return ws.ws_row < 3 ? 3 : ws.ws_row > 250 ? 250 : ws.ws_row;
    s = getenv("LINES");
    if (s && parse_number(s, &n) && n >= 3 && n <= 250) return n;
    return 24;
}

/* Limit status/menu text to the terminal width. UTF-8 multibyte sequences
 * are kept intact. Article rows themselves were laid out by the server. */
static void print_short(const char *s, int cols)
{
    int n, i;
    unsigned char c;
    while (*s && cols > 0) {
        c = (unsigned char)*s;
        n = c >= 0xf0 ? 4 : c >= 0xe0 ? 3 : c >= 0xc0 ? 2 : 1;
        for (i = 1; i < n && s[i] && ((unsigned char)s[i] & 0xc0) == 0x80; ++i) {}
        if (i != n) n = 1;
        if (c >= 32 && c != 127) fwrite(s, 1, (size_t)n, stdout);
        /* Conservative for CJK and emoji; no wcwidth dependency. */
        cols -= n >= 3 ? 2 : 1;
        s += n;
    }
}

static void status_line(int rows, int cols, const char *s)
{
    printf("\033[%d;1H\033[0m\033[K\033[7m", rows);
    print_short(s, cols - 1);
    fputs("\033[0m", stdout);
    fflush(stdout);
}

static int raw_char(void)
{
    unsigned char c;
    ssize_t n;
    if (stop_pager || resize_pager) return -1;
    n = read(STDIN_FILENO, &c, 1);
    if (n != 1) return -1;
    return c;
}

static int escape_char(void)
{
    fd_set f;
    struct timeval tv;
    FD_ZERO(&f); FD_SET(STDIN_FILENO, &f);
    tv.tv_sec = 0; tv.tv_usec = 150000;
    if (select(STDIN_FILENO + 1, &f, NULL, NULL, &tv) <= 0) return -1;
    return raw_char();
}

#define KEY_UP 256
#define KEY_DOWN 257
#define KEY_PGUP 258
#define KEY_PGDN 259
#define KEY_HOME 260
#define KEY_END 261
#define KEY_BACK 262
#define KEY_FORWARD 263
#define KEY_CLICK 264
#define KEY_WHEEL_UP 265
#define KEY_WHEEL_DOWN 266
#define KEY_IGNORE 267

/* SGR mouse reporting (1006) uses decimal 1-based cell coordinates.
 * Also accept legacy X10/normal tracking reports from older xterms. */
static int mouse_report(int sgr)
{
    int c, values[3], slot, digits, length, release;
    if (!sgr) {
        values[0] = escape_char(); values[1] = escape_char();
        values[2] = escape_char();
        if (values[0] < 32 || values[1] < 33 || values[2] < 33)
            return KEY_IGNORE;
        values[0] -= 32; values[1] -= 32; values[2] -= 32;
        release = (values[0] & 3) == 3;
    } else {
        slot = digits = length = 0;
        values[0] = values[1] = values[2] = 0;
        for (;;) {
            c = escape_char();
            if (c < 0 || ++length > 40) return KEY_IGNORE;
            if (c >= '0' && c <= '9') {
                if (++digits > 5) return KEY_IGNORE;
                values[slot] = values[slot] * 10 + c - '0';
            } else if (c == ';' && slot < 2 && digits) {
                ++slot; digits = 0;
            } else if ((c == 'M' || c == 'm') && slot == 2 && digits) {
                release = c == 'm';
                break;
            } else return KEY_IGNORE;
        }
    }
    if (!active_mouse || release || values[1] < 1 || values[2] < 1)
        return KEY_IGNORE;
    mouse_x = values[1]; mouse_y = values[2];
    if (values[0] == 64) return KEY_WHEEL_UP;
    if (values[0] == 65) return KEY_WHEEL_DOWN;
    /* Only a bare left-button press; never follow on release or drag. */
    if (values[0] == 0) return KEY_CLICK;
    return KEY_IGNORE;
}

static int read_key(void)
{
    int c, b;
    c = raw_char();
    if (c != 27) return c;
    b = escape_char();
    if (b != '[' && b != 'O') return 27;
    c = b;
    b = escape_char();
    if (c == '[' && b == '<') return mouse_report(1);
    if (c == '[' && b == 'M') return mouse_report(0);
    switch (b) {
    case 'A': return KEY_UP; case 'B': return KEY_DOWN;
    case 'D': return KEY_BACK; case 'C': return KEY_FORWARD; case 'H': return KEY_HOME; case 'F': return KEY_END;
    case '5': escape_char(); return KEY_PGUP;
    case '6': escape_char(); return KEY_PGDN;
    case '1': case '7': escape_char(); return KEY_HOME;
    case '4': case '8': escape_char(); return KEY_END;
    default: return 27;
    }
}

static int prompt(int rows, int cols, const char *label, char *buf,
                  size_t capacity, int initial)
{
    size_t used;
    int key;
    used = 0;
    if (initial >= 32 && initial < 127 && capacity > 1) buf[used++] = (char)initial;
    buf[used] = '\0';
    for (;;) {
        printf("\033[%d;1H\033[0m\033[K", rows);
        fputs(label, stdout);
        /* Show the end of long prompts rather than wrapping the status row. */
        print_short(buf + (used > (size_t)(cols / 2) ? used - (size_t)(cols / 2) : 0),
                    cols - (int)strlen(label) - 1);
        fflush(stdout);
        key = read_key();
        if (key == '\r' || key == '\n') return used != 0;
        if (key == 27 || key < 0) return 0;
        if (key == 127 || key == 8) {
            if (used) {
                --used;
                while (used && ((unsigned char)buf[used] & 0xc0) == 0x80) --used;
                buf[used] = '\0';
            }
        } else if (key >= 32 && key < 256 && key != 127 && used + 1 < capacity) {
            buf[used++] = (char)key; buf[used] = '\0';
        }
    }
}

/* Search through the visible text, not the ANSI styling. */
static int matches(const char *line, const char *needle)
{
    const char *s, *p, *q;
    for (s = line; *s;) {
        if (*s == '\033' && s[1] == '[') {
            s += 2; while (*s && *s != 'm') ++s;
            if (*s) ++s;
            continue;
        }
        p = s; q = needle;
        while (*p && *q) {
            if (*p == '\033' && p[1] == '[') {
                p += 2; while (*p && *p != 'm') ++p;
                if (*p) ++p;
                continue;
            }
            if (tolower((unsigned char)*p) != tolower((unsigned char)*q)) break;
            ++p; ++q;
        }
        if (!*q) return 1;
        ++s;
    }
    return 0;
}

static int find_text(struct Page *p, size_t *top, const char *needle, int backwards)
{
    size_t i, n;
    if (!*needle || !p->count) return 0;
    n = *top;
    for (i = 0; i < p->count; ++i) {
        n = backwards ? (n ? n - 1 : p->count - 1) : (n + 1) % p->count;
        if (matches(p->lines[n], needle)) { *top = n; return 1; }
    }
    return 0;
}

static size_t max_top(size_t count, int rows)
{
    return count > (size_t)(rows - 1) ? count - (size_t)(rows - 1) : 0;
}

static const char *menu_color(const char *style)
{
    if (equal(style, "ANSI-CLASSIC")) return "\033[0;37;44m";
    if (equal(style, "ANSI-LIGHT")) return "\033[0;30;47m";
    if (equal(style, "ANSI-DARK")) return "\033[0;37;40m";
    return "\033[0m";
}

static void draw_page(struct Page *p, struct Nav *nav, int menu, size_t menu_top,
                      int rows, int cols, const char *message, const char *style,
                      struct Nav *history, int hist_count, int hist_pos)
{
    char status[256], prefix[40];
    size_t i, index, count, top;
    int r;
    top = menu ? menu_top : nav->top;
    count = menu == 2 ? (size_t)hist_count : menu == 3 ? p->nsections : menu ? p->nlinks : p->count;
    fputs(menu_color(style), stdout);
    fputs("\033[H\033[2J", stdout);
    for (r = 1; r < rows; ++r) {
        index = top + (size_t)(r - 1);
        if (index >= count) break;
        printf("\033[%d;1H", r);
        if (menu == 2) {
            struct Nav *item = &history[index];
            fputs(menu_color(style), stdout);
            sprintf(prefix, "%c%lu. ", index == (size_t)hist_pos ? '>' : ' ',
                    (unsigned long)index + 1);
            fputs(prefix, stdout);
            if (equal(item->mode, "SEARCH") || equal(item->mode, "TITLES")) {
                fputs("Search: ", stdout);
                print_short(item->query, cols - (int)strlen(prefix) - 8);
            } else print_short(item->query, cols - (int)strlen(prefix));
        } else if (menu == 3) {
            fputs(menu_color(style), stdout);
            sprintf(prefix, "%lu. ", (unsigned long)index + 1);
            fputs(prefix, stdout);
            print_short(p->sections[index].label, cols - (int)strlen(prefix));
        } else if (menu) {
            fputs(menu_color(style), stdout);
            sprintf(prefix, "[L%lu] ", (unsigned long)index + 1);
            fputs(prefix, stdout);
            print_short(p->links[index].label, cols - (int)strlen(prefix));
        } else {
            /* The server has already wrapped to the negotiated width. */
            fputs(p->lines[index], stdout);
        }
        fputs("\033[0m", stdout);
    }
    if (*message) {
        status_line(rows, cols, message);
        return;
    }
    i = top + (size_t)(rows - 1);
    if (i > count) i = count;
    if (menu == 2) {
        sprintf(status, "History %d/%d | # open H return", hist_pos + 1, hist_count);
    } else if (menu == 3) {
        sprintf(status, "Contents %lu/%lu | # jump t return", (unsigned long)i, (unsigned long)count);
    } else if (cols < 45) {
        if (menu) sprintf(status, "L %lu/%lu # l q", (unsigned long)i, (unsigned long)count);
        else sprintf(status, "%lu/%lu L%lu b/f H q", (unsigned long)i,
                     (unsigned long)count, (unsigned long)p->nlinks);
    } else if (menu) {
        sprintf(status, "Links %lu/%lu | number+Enter open | l return | q quit",
                (unsigned long)i, (unsigned long)count);
    } else {
        sprintf(status, "%lu/%lu | %lu links | ^F/^B /find t l/# b/f H q",
                (unsigned long)i, (unsigned long)count, (unsigned long)p->nlinks);
    }
    status_line(rows, cols, status);
}

static void show_help(int rows, int cols, const char *style)
{
    static const char *items[] = {
        "RetroWiki keys", "Space/^F: next page", "^B: previous page",
        "j/k: down/up", "g/G: start/end", "/: find text", "n/N: next/prev match",
        "t: table of contents", "l: list links", "Number+Enter: follow", "Mouse: click link; wheel scroll", "b/Left: article back", "f/Right: article forward", "H: browsing history",
        "o: open article", "s: search Wikipedia", "q: quit"
    };
    size_t i, offset, n;
    int k, row;
    offset = 0; n = sizeof(items) / sizeof(items[0]);
    while (!stop_pager && !resize_pager) {
        fputs(menu_color(style), stdout);
        fputs("\033[H\033[2J", stdout);
        for (row = 1, i = offset; row < rows && i < n; ++row, ++i) {
            printf("\033[%d;1H", row);
            print_short(items[i], cols);
        }
        status_line(rows, cols, "Space/^B more | any key return");
        k = read_key();
        if ((k == ' ' || k == 6 || k == KEY_PGDN) && i < n) offset = i;
        else if ((k == 2 || k == KEY_PGUP) && offset) offset = offset > (size_t)(rows - 1) ?
                offset - (size_t)(rows - 1) : 0;
        else break;
    }
}

/* Count real terminal cells rather than UTF-8 bytes, and skip ANSI before
 * hit testing. wcwidth is provided by libc, not an X or curses library. */
static int text_columns(const char *s, size_t length)
{
    size_t i, n, j;
    unsigned long cp;
    unsigned char lead;
    int w, total;
    total = 0;
    for (i = 0; i < length; i += n) {
        lead = (unsigned char)s[i];
        n = lead >= 0xf0 ? 4 : lead >= 0xe0 ? 3 : lead >= 0xc0 ? 2 : 1;
        if (i + n > length) n = 1;
        cp = n == 4 ? lead & 7 : n == 3 ? lead & 15 : n == 2 ? lead & 31 : lead;
        for (j = 1; j < n; ++j) {
            if (((unsigned char)s[i + j] & 0xc0) != 0x80) break;
            cp = (cp << 6) | ((unsigned char)s[i + j] & 0x3f);
        }
        if (j != n) { n = 1; cp = lead; }
        w = wcwidth((wchar_t)cp);
        if (w < 0) {
            /* --utf8 in a C locale: approximate the common wide and
             * combining ranges, while ASCII continues to be exact. */
            if ((cp >= 0x300 && cp <= 0x36f) ||
                (cp >= 0xfe00 && cp <= 0xfe0f)) w = 0;
            else if ((cp >= 0x1100 && cp <= 0x115f) ||
                     (cp >= 0x2e80 && cp <= 0xa4cf) ||
                     (cp >= 0xac00 && cp <= 0xd7a3) ||
                     (cp >= 0xf900 && cp <= 0xfaff) ||
                     (cp >= 0xff01 && cp <= 0xff60) ||
                     (cp >= 0x1f300 && cp <= 0x1faff) ||
                     (cp >= 0x20000 && cp <= 0x3fffd)) w = 2;
            else w = 1;
        }
        total += w;
    }
    return total;
}

static int link_at_column(struct Page *page, const char *line, int x)
{
    char *plain, *out, *marker, *end, *start;
    const char *s, *label;
    size_t label_len;
    long id;
    int result, left, right;
    plain = (char *)malloc(strlen(line) + 1);
    if (!plain) return 0;
    out = plain;
    for (s = line; *s;) {
        if (*s == '\033' && s[1] == '[') {
            s += 2;
            while (*s && *s != 'm') ++s;
            if (*s) ++s;
        } else *out++ = *s++;
    }
    *out = '\0';
    result = 0;
    marker = plain;
    while ((marker = strstr(marker, "[L")) != NULL) {
        if (!isdigit((unsigned char)marker[2])) { marker += 2; continue; }
        errno = 0;
        id = strtol(marker + 2, &end, 10);
        if (errno || *end != ']' || id < 1 || (unsigned long)id > page->nlinks) {
            marker += 2; continue;
        }
        start = marker;
        /* If the actual visible label is immediately before this marker,
         * make the text clickable too. Repeated links with a different
         * label or a line break still have an exact marker hit target. */
        label = page->links[id - 1].label;
        label_len = strlen(label);
        while (start > plain && start[-1] == ' ') --start;
        if (!label_len || (size_t)(start - plain) < label_len ||
                memcmp(start - label_len, label, label_len))
            start = marker;
        else start -= label_len;
        left = text_columns(plain, (size_t)(start - plain)) + 1;
        right = text_columns(plain, (size_t)(end + 1 - plain));
        if (x >= left && x <= right) { result = (int)id; break; }
        marker = end + 1;
    }
    free(plain);
    return result;
}

/* A detached supervisor owns the image until the foreground viewer
 * exits. Double fork avoids accumulating children in the pager; the
 * close-on-exec pipe lets the pager report launch failures immediately. */
static int launch_viewer(const char *viewer, const char *filename, const char *dir)
{
    int report[2], status, nullfd;
    pid_t pid, child, waited;
    char failure;
    ssize_t n;
    if (pipe(report) < 0) return 0;
    if (fcntl(report[1], F_SETFD, FD_CLOEXEC) < 0) {
        close(report[0]); close(report[1]); return 0;
    }
    pid = fork();
    if (pid == 0) {
        close(report[0]);
        if (setsid() < 0) goto failed;
        child = fork();
        if (child < 0) goto failed;
        if (child > 0) _exit(0);
        /* Detached supervisor: never touch the pager's terminal. */
        signal(SIGCHLD, SIG_DFL);
        nullfd = open("/dev/null", O_RDWR);
        if (nullfd < 0) goto failed;
        if (dup2(nullfd, STDIN_FILENO) < 0 ||
            dup2(nullfd, STDOUT_FILENO) < 0 ||
            dup2(nullfd, STDERR_FILENO) < 0) goto failed;
        if (nullfd > STDERR_FILENO) close(nullfd);
        child = fork();
        if (child < 0) goto failed;
        if (child == 0) {
            execlp(viewer, viewer, filename, (char *)NULL);
            /* If exec fails, close the pipe after reporting the failure. */
            failure = 'E';
            (void)write(report[1], &failure, 1);
            _exit(127);
        }
        close(report[1]);
        do { waited = waitpid(child, &status, 0); }
        while (waited < 0 && errno == EINTR);
        unlink(filename); rmdir(dir);
        _exit(0);
failed:
        failure = 'E';
        (void)write(report[1], &failure, 1);
        _exit(1);
    }
    close(report[1]);
    if (pid < 0) { close(report[0]); return 0; }
    do { waited = waitpid(pid, &status, 0); }
    while (waited < 0 && errno == EINTR);
    do { n = read(report[0], &failure, 1); }
    while (n < 0 && errno == EINTR);
    close(report[0]);
    return waited == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0 && n == 0;
}

/* Download a tightly bounded binary bitmap into a private directory.
 * Transfer ownership to the detached supervisor only after launch. */
static int external_image(struct Client *c, const char *path, char *message, size_t cap)
{
    struct Client image = *c;
    char dir[] = "/tmp/retrowiki-XXXXXX", filename[80], height[16], buf[4096];
    unsigned long remaining;
    FILE *in, *out;
    size_t n, want;
    int err, ok;
    image.width = c->image_width;
    image.style = c->image_depth == 4 ? "BMP4" : "BMP8";
    sprintf(height, "%d", c->image_height);
    in = open_response(&image, "BITMAP", path, height, 0, &remaining, &err);
    if (!in) {
        snprintf(message, cap, "Bitmap request failed"); return 0;
    }
    if (err) {
        n = remaining < cap - 1 ? (size_t)remaining : cap - 1;
        n = fread(message, 1, n, in);
        message[n] = '\0';
        for (want = 0; want < n; ++want)
            if ((unsigned char)message[want] < 32) message[want] = ' ';
        fclose(in); return 0;
    }
    if (remaining < 54 || remaining > 1024UL * 768UL + 2048UL || !mkdtemp(dir)) {
        fclose(in); snprintf(message, cap, "Invalid bitmap or cannot create temporary directory");
        return 0;
    }
    sprintf(filename, "%s/image.bmp", dir);
    out = fopen(filename, "wb");
    ok = out != NULL;
    if (out) {
        want = remaining < sizeof(buf) ? (size_t)remaining : sizeof(buf);
        n = fread(buf, 1, want, in);
        if (n < 2 || buf[0] != 'B' || buf[1] != 'M' ||
                fwrite(buf, 1, n, out) != n) ok = 0;
        remaining -= (unsigned long)n;
        while (ok && remaining) {
            want = remaining < sizeof(buf) ? (size_t)remaining : sizeof(buf);
            n = fread(buf, 1, want, in);
            if (!n || fwrite(buf, 1, n, out) != n) { ok = 0; break; }
            remaining -= (unsigned long)n;
        }
        if (fclose(out) || remaining) ok = 0;
    }
    fclose(in);
    if (ok) {
        if (launch_viewer(c->viewer, filename, dir)) {
            snprintf(message, cap, "Image viewer launched");
            return 1;
        }
        snprintf(message, cap, "Image viewer failed to launch");
    } else snprintf(message, cap, "Could not save bitmap");
    unlink(filename); rmdir(dir);
    return 0;
}

static int image_size(const char *s, int *width, int *height)
{
    char *end;
    long w, h;
    errno = 0;
    w = strtol(s, &end, 10);
    if (errno || end == s || (*end != 'x' && *end != 'X') || w < 1 || w > 1024) return 0;
    s = end + 1;
    h = strtol(s, &end, 10);
    if (errno || end == s || *end || h < 1 || h > 768) return 0;
    *width = (int)w; *height = (int)h;
    return 1;
}

static int browse_article(struct Client *client, const char *mode,
                          const char *query, const char *section, const char *term)
{
    struct Page page;
    struct Nav *nav, next, history[HISTORY_LIMIT];
    size_t menu_top, *top, count, jump, limit;
    int hist_count, hist_pos, target, menu, rows, cols, key, num, newwidth, oldwidth, local_jump;
    const char *link;
    char message[256], input[MAX_REQUEST], needle[512];
    memset(&page, 0, sizeof(page));
    memset(history, 0, sizeof(history));
    memset(message, 0, sizeof(message));
    hist_count = 1; hist_pos = 0; nav = &history[0];
    if (!nav_init(nav, mode, query, section)) return 1;
    if (!fetch_page(client, nav, &page, message, sizeof(message))) {
        fprintf(stderr, "wiki: %s\n", message);
        nav_free(nav); return 1;
    }
    canonicalize(nav, &page);
    if (!start_term(term, client->mouse)) {
        free_page(&page); nav_free(nav);
        return stream_article(client, mode, query, section);
    }
    menu = 0; menu_top = 0; needle[0] = '\0';
    while (!stop_pager) {
        if (resize_pager) {
            resize_pager = 0;
            newwidth = terminal_width();
            if (client->fixed_width > 0 && client->fixed_width < newwidth)
                newwidth = client->fixed_width;
            if (newwidth != client->width) {
                oldwidth = client->width;
                client->width = newwidth;
                if (fetch_page(client, nav, &page, message, sizeof(message))) {
                    canonicalize(nav, &page);
                } else client->width = oldwidth;
            }
        }
        rows = terminal_height(); cols = terminal_width();
        top = menu ? &menu_top : &nav->top;
        count = menu == 2 ? (size_t)hist_count : menu == 3 ? page.nsections : menu ? page.nlinks : page.count;
        limit = max_top(count, rows);
        if (*top > limit) *top = limit;
        draw_page(&page, nav, menu, menu_top, rows, cols, message, client->style, history, hist_count, hist_pos);
        message[0] = '\0';
        do { key = read_key(); } while (key == KEY_IGNORE && !stop_pager && !resize_pager);
        if (key < 0) {
            if (!resize_pager) break;
            continue;
        }
        if (key == KEY_IGNORE) continue;
        if (key == KEY_WHEEL_UP || key == KEY_WHEEL_DOWN) {
            if (key == KEY_WHEEL_UP) *top = *top > 3 ? *top - 3 : 0;
            else *top = *top + 3 > limit ? limit : *top + 3;
            continue;
        }
        if (key == KEY_CLICK) {
            size_t index;
            if (mouse_y < 1 || mouse_y >= rows || mouse_x < 1 || mouse_x > cols)
                continue;
            index = *top + (size_t)(mouse_y - 1);
            if (index >= count) continue;
            if (menu) num = (int)index + 1;
            else num = link_at_column(&page, page.lines[index], mouse_x);
            if (!num) continue;
        }
        if (key == 'q' || key == 'Q') break;
        if (key == 't') {
            if (!page.nsections) { strcpy(message, "No sections"); continue; }
            menu = menu == 3 ? 0 : 3; menu_top = 0; continue;
        }
        if (key == 'H') {
            menu = menu == 2 ? 0 : 2;
            menu_top = (size_t)hist_pos;
            continue;
        }
        if (key == 'l' || key == 27) {
            menu = key == 27 ? 0 : menu == 1 ? 0 : 1;
            menu_top = 0; continue;
        }
        if (key == 'b' || key == 'B' || key == KEY_BACK || key == 127 || key == 8 ||
                key == 'f' || key == 'F' || key == KEY_FORWARD) {
            if (menu) { menu = 0; continue; }
            target = hist_pos + (key == 'f' || key == 'F' || key == KEY_FORWARD ? 1 : -1);
            if (target < 0 || target >= hist_count) {
                strcpy(message, target < 0 ? "No previous article" : "No forward article");
                continue;
            }
            if (fetch_page(client, &history[target], &page, message, sizeof(message))) {
                hist_pos = target; nav = &history[hist_pos]; canonicalize(nav, &page);
            }
            continue;
        }
        if (key == ' ' || key == 6 || key == KEY_PGDN) {
            jump = (size_t)(rows > 3 ? rows - 2 : 1);
            *top = *top + jump > limit ? limit : *top + jump; continue;
        }
        if (key == 2 || key == KEY_PGUP) {
            jump = (size_t)(rows > 3 ? rows - 2 : 1);
            *top = *top > jump ? *top - jump : 0; continue;
        }
        if (key == 'j' || key == KEY_DOWN || key == '\n' || key == '\r') {
            if (*top < limit) ++*top;
            continue;
        }
        if (key == 'k' || key == KEY_UP) { if (*top) --*top; continue; }
        if (key == 'g' || key == KEY_HOME) { *top = 0; continue; }
        if (key == 'G' || key == KEY_END) { *top = limit; continue; }
        if (key == '/' || key == 'n' || key == 'N') {
            if (menu) { strcpy(message, "Return to article to find text"); continue; }
            if (key == '/') {
                if (!prompt(rows, cols, "/", input, sizeof(needle), 0)) continue;
                strcpy(needle, input);
            }
            if (key == '/' && (stop_pager || resize_pager)) continue;
            if (!find_text(&page, &nav->top, needle, key == 'N')) strcpy(message, "Not found");
            continue;
        }
        if ((key >= '0' && key <= '9') || key == 'o' || key == 's' || key == KEY_CLICK) {
            local_jump = 0;
            if (key == 'o' || key == 's') {
                if (!prompt(rows, cols, key == 'o' ? "Open: " : "Search: ",
                            input, sizeof(input) - 100, 0)) continue;
                if (!nav_init(&next, key == 'o' ? "GET" : "SEARCH", input, "")) break;
            } else {
                if (key != KEY_CLICK) {
                    if (!prompt(rows, cols, menu == 2 ? "History: " : menu == 3 ? "Section: " : "Link: ", input, 12, key)) continue;
                    if (!parse_number(input, &num)) num = 0;
                }
                if (menu == 2) {
                    if (num < 1 || num > hist_count) {
                        strcpy(message, "No such history entry"); continue;
                    }
                    target = num - 1;
                    if (target == hist_pos || fetch_page(client, &history[target], &page,
                            message, sizeof(message))) {
                        hist_pos = target; nav = &history[hist_pos];
                        canonicalize(nav, &page); menu = 0;
                    }
                    continue;
                }
                if (num < 1 || (size_t)num > (menu == 3 ? page.nsections : page.nlinks)) {
                    strcpy(message, "No such link or section"); continue;
                }
                link = menu == 3 ? page.sections[num - 1].path : page.links[num - 1].path;
                if (menu == 3 || !strncmp(link, "@line:", 6)) {
                    if (!parse_number(link + (menu == 3 ? 0 : 6), &target) ||
                            (size_t)target >= page.count) {
                        strcpy(message, "Invalid jump target"); continue;
                    }
                    if (!nav_init(&next, nav->mode, nav->query, nav->section)) break;
                    next.top = (size_t)target; next.width = nav->width;
                    local_jump = 1;
                } else if (!strncmp(link, "@image:", 7)) {
                    if (client->viewer && *client->viewer) {
                        status_line(rows, cols, "Opening external image viewer...");
                        external_image(client, link + 7, message, sizeof(message));
                        menu = 0;
                        continue;
                    }
                    if (!nav_init(&next, "IMAGE", link + 7, "")) break;
                } else if (!strncmp(link, "@anchor:", 8)) {
                    strcpy(message, "Reference target not available"); continue;
                } else if (!nav_init(&next, "PATH", link, "")) break;
            }
            if (local_jump || fetch_page(client, &next, &page, message, sizeof(message))) {
                /* New successful navigation replaces the forward branch. */
                while (hist_count > hist_pos + 1) nav_free(&history[--hist_count]);
                if (hist_count == HISTORY_LIMIT) {
                    nav_free(&history[0]);
                    memmove(history, history + 1, (HISTORY_LIMIT - 1) * sizeof(*history));
                    --hist_count;
                }
                hist_pos = hist_count++;
                history[hist_pos] = next;
                nav = &history[hist_pos];
                canonicalize(nav, &page);
                menu = 0; menu_top = 0;
            } else nav_free(&next);
            continue;
        }
        if (key == '?' || key == 'h') show_help(rows, cols, client->style);
    }
    finish_term();
    while (hist_count) nav_free(&history[--hist_count]);
    free_page(&page);
    return 0;
}

int main(int argc, char **argv)
{
    const char *host, *s, *mode, *section, *term, *theme, *style;
    char query[MAX_REQUEST];
    int port, width, ascii, color, no_pager, tty, i, options, capable;
    int fixed_width, mouse;
    size_t used, len;
    struct Client client;

    host = getenv("WIKI_HOST");
    if (!host || !*host) host = "localhost";
    port = DEFAULT_PORT;
    s = getenv("WIKI_PORT");
    if (s && (!parse_number(s, &port) || port == 0)) {
        fputs("wiki: invalid WIKI_PORT\n", stderr);
        return 2;
    }
    client.viewer = getenv("WIKI_VIEWER");
    client.image_width = 320; client.image_height = 240; client.image_depth = 8;
    s = getenv("WIKI_IMAGE_SIZE");
    if (s && !image_size(s, &client.image_width, &client.image_height)) goto bad_args;
    s = getenv("WIKI_IMAGE_DEPTH");
    if (s && (!parse_number(s, &client.image_depth) ||
              (client.image_depth != 4 && client.image_depth != 8))) goto bad_args;
    theme = getenv("WIKI_THEME");
    tty = isatty(STDOUT_FILENO);
    term = getenv("TERM");
    ascii = !utf8_locale();
    /* Unknown/legacy terminals get plain text automatically. */
    capable = term && (strstr(term, "xterm") || strstr(term, "ansi") ||
            strstr(term, "linux") || strstr(term, "screen") ||
            strstr(term, "tmux") || strstr(term, "rxvt") ||
            strstr(term, "vt100") || strstr(term, "vt220") ||
            strstr(term, "alacritty") || strstr(term, "kitty") ||
            strstr(term, "wezterm") || strstr(term, "foot"));
    mouse = term && (strstr(term, "xterm") || strstr(term, "screen") ||
            strstr(term, "tmux") || strstr(term, "rxvt") ||
            strstr(term, "alacritty") || strstr(term, "kitty") ||
            strstr(term, "wezterm") || strstr(term, "foot"));
    s = getenv("WIKI_MOUSE");
    if (s && equal(s, "0")) mouse = 0;
    else if (s && equal(s, "1")) mouse = 1;
    color = tty && capable;
    if (getenv("NO_COLOR")) color = 0;
    width = tty ? terminal_width() : 0;
    no_pager = 0;
    fixed_width = -1;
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
            else if (equal(s, "--viewer")) {
                if (++i == argc) goto bad_args;
                client.viewer = argv[i];
            } else if (equal(s, "--image-size")) {
                if (++i == argc || !image_size(argv[i], &client.image_width, &client.image_height))
                    goto bad_args;
            } else if (equal(s, "--image-depth")) {
                if (++i == argc || !parse_number(argv[i], &client.image_depth) ||
                    (client.image_depth != 4 && client.image_depth != 8)) goto bad_args;
            }
            else if (equal(s, "--mouse")) mouse = 1;
            else if (equal(s, "--no-mouse")) mouse = 0;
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
                fixed_width = width;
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
        strlen(query) + strlen(section) + 100 >= MAX_REQUEST)
        goto bad_args;
    style = theme_style(theme);
    if (!style) {
        fputs("wiki: unknown theme; use auto, dark, light or classic\n", stderr);
        return 2;
    }
    signal(SIGPIPE, SIG_IGN);
    client.host = host; client.port = port; client.ascii = ascii;
    client.style = color ? style : "PLAIN"; client.width = width;
    client.fixed_width = fixed_width; client.mouse = mouse;
    if (tty && isatty(STDIN_FILENO) && capable && !no_pager) {
        if (width == 0 || width > terminal_width()) client.width = terminal_width();
        return browse_article(&client, mode, query, section, term);
    }
    return stream_article(&client, mode, query, section);
bad_args:
    usage(stderr);
    return 2;
}

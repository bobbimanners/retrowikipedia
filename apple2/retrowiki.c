/* RetroWiki A2: ProDOS SYS, enhanced //e 128K, Uthernet-II.
 * Text is streamed one screen at a time; image banks are server-rendered. */
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include "config.h"
#include "w5100.h"

#ifdef UI_TEST
static uint8_t test_memory[65536];
#define IO(a) test_memory[(uint16_t)(a)]
extern uint8_t test_key(void);
#else
#define IO(a) (*(volatile uint8_t *)(uintptr_t)(a))
#endif
#define SW(a) (IO(a)=0)
#define LOW __attribute__((section(".lowscratch"),used))
#define PAGE_BYTES 8192
#define SHADOW_LOW 0x1600
#define QUERY_MAX 255
#define ROWS 22
#define HISTORY 6

/* Identical reservations to the proven RetroMap linker layout.
 * Config MLI and DHCP/DNS reuse portions before graphics are fetched. */
uint8_t screens[PAGE_BYTES+PAGE_BYTES-SHADOW_LOW] __attribute__((section(".dhgr"),aligned(8192),used));
uint8_t shadow_low[SHADOW_LOW] __attribute__((section(".shadowlow"),used));
uint16_t auxaddr __attribute__((used));
uint8_t auxtext[40] __attribute__((used));
extern void copy_aux(void);
extern void copy_text_aux(void);
static uint8_t rx[256] LOW;
static char line[256] LOW;
static uint16_t rxpos,rxlen;
static uint32_t remaining;
static char request[320];
static char error[81];
enum { GET, PATH, SEARCH, TITLES, RANDOM };
static const char *const modes[]={"GET","PATH","SEARCH","TITLES","RANDOM"};
typedef struct {
    char query[QUERY_MAX+1];
    uint16_t page,pages;
    uint8_t mode;
} Nav;
static Nav history[HISTORY],candidate;
static uint8_t hist_count,hist_pos;
static uint8_t columns=80;

static HIGH void text_mode(void)
{
    SW(0xc000); SW(0xc002); SW(0xc004);
    if(columns==80) SW(0xc00d); else SW(0xc00c);
    SW(0xc05f); SW(0xc054); SW(0xc051);
}
static HIGH void graphics_mode(void)
{
    SW(0xc000); SW(0xc002); SW(0xc004);
    SW(0xc00d); SW(0xc055); SW(0xc057); SW(0xc05e); SW(0xc052); SW(0xc050);
}
/* Apple II inverse uppercase/symbols occupy $00-$3F, not ASCII
 * with bit 7 cleared (which would flash $40-$7F). Keep input text
 * normal video to preserve lowercase and the exact query spelling. */
static HIGH uint8_t screen_code(uint8_t c,uint8_t inverse)
{
    if(c<32||c>126)c='?';
    if(!inverse)return c|128;
    if(c>='a'&&c<='z')c-=32;
    if(c>95)c='?';
    return c&63;
}
static HIGH void write_line(uint8_t row,const char *p,uint8_t inverse)
{
    volatile uint8_t *out;
    uint8_t i,c;
    if(row>=24)return;
    auxaddr=0x0400u+((uint16_t)(row&7)<<7)+(uint16_t)(row>>3)*40;
    out=&IO(auxaddr);
    if(columns==80) {
        for(i=0;i<40;i++) {
            c=*p?(uint8_t)*p++:' '; auxtext[i]=screen_code(c,inverse);
            c=*p?(uint8_t)*p++:' '; out[i]=screen_code(c,inverse);
        }
        copy_text_aux();
    } else {
        for(i=0;i<40;i++) { c=*p?(uint8_t)*p++:' '; out[i]=screen_code(c,inverse); }
    }
}
static HIGH void textline(uint8_t row,const char *p)
{
    write_line(row,p,0);
}
static HIGH void statusline(const char *p)
{
    write_line(23,p,1);
}
static HIGH void clear(void)
{
    uint8_t i;
    for(i=0;i<24;i++)textline(i,"");
}
void net_progress(const char *s) { statusline(s); }
static HIGH uint8_t key(void)
{
#ifdef UI_TEST
    return test_key();
#else
    uint8_t c;
    do { c=IO(0xc000); } while(!(c&128));
    (void)IO(0xc010);
    return c&127;
#endif
}
int abort_requested(void)
{
    if(IO(0xc000)==0x9b) { (void)IO(0xc010); return 1; }
    return 0;
}
static HIGH char *append(char *p,const char *s)
{
    while(*s)*p++=*s++;
    *p=0;return p;
}
static HIGH char *decimal(char *p,uint16_t v)
{
    static const uint16_t powers[]={10000,1000,100,10,1};
    uint8_t i,d,started=0;
    for(i=0;i<5;i++) {
        d=0;while(v>=powers[i]){v-=powers[i];d++;}
        if(d||started||i==4){*p++=(char)('0'+d);started=1;}
    }
    *p=0;return p;
}
static HIGH void set_error(const char *s)
{
    uint8_t i=0;
    if(!s)s="Network request failed";
    while(*s && i<80) { error[i++]=(*s>=32&&*s<=126)?*s:'?';s++; }
    error[i]=0;
}
static HIGH int raw_get(void)
{
    if(rxpos==rxlen) {
        rxlen=net_read(rx,sizeof rx);rxpos=0;
        if(!rxlen)return -1;
    }
    return rx[rxpos++];
}
static HIGH int body_get(void)
{
    int c;
    if(!remaining)return -1;
    c=raw_get();
    if(c>=0)remaining--;
    return c;
}
static HIGH int readline(uint8_t framed)
{
    uint16_t i=0;
    int c;
    do {
        c=framed?body_get():raw_get();
        if(c<0)return 0;
        if(c=='\n'){line[i]=0;return 1;}
        if(c<32 || i>=255)return 0;
        line[i++]=(char)c;
    } while(1);
}
static HIGH int body_read(uint8_t *p,uint16_t n)
{
    uint16_t count;
    if(remaining<n)return 0;
    while(n) {
        if(rxpos==rxlen) {
            rxlen=net_read(rx,sizeof rx);rxpos=0;
            if(!rxlen)return 0;
        }
        count=rxlen-rxpos;if(count>n)count=n;
        memcpy(p,rx+rxpos,count);
        p+=count;rxpos+=count;n-=count;remaining-=count;
    }
    return 1;
}
static HIGH int response(void)
{
    const char *p;
    int32_t size;
    if(!readline(0))return 0;
    if(!strncmp(line,"OK ",3)) {
        p=line+3;
        if(!parse_number(&p,&size)||*p||size<1||size>16388)return 0;
        remaining=(uint32_t)size;return 1;
    }
    if(!strncmp(line,"ERR ",4)) {
        p=line+4;
        if(parse_number(&p,&size)&&!*p&&size>0&&size<=16388) {
            remaining=(uint32_t)size;
            if(readline(1))set_error(line);
        }
    }
    return 0;
}
static HIGH int page_header(Nav *n)
{
    const char *p=line+4;
    const char *end;
    int32_t page,pages;
    uint8_t i;
    if(strncmp(line,"A2P ",4))return 0;
    end=strchr(p,' ');if(!end)return 0;
    for(i=0;i<5;i++)if(strlen(modes[i])==(size_t)(end-p)&&!strncmp(p,modes[i],(size_t)(end-p)))break;
    if(i==5)return 0;
    p=end;
    if(!parse_number(&p,&page)||!parse_number(&p,&pages)||*p||
       page<0||pages<1||pages>65535L||page>=pages)return 0;
    if(!readline(1))return 0;
    n->mode=i;n->page=(uint16_t)page;n->pages=(uint16_t)pages;
    strcpy(n->query,line);return 1;
}
static HIGH void footer(const Nav *n)
{
    const char *q=n->query;
    char *p=append(line,"RETROWIKI  PAGE ");
    p=decimal(p,n->page+1);*p++='/';p=decimal(p,n->pages);
    p=append(p,"  ");
    while(*q && p-line<columns)*p++=*q++;
    *p=0;
    textline(0,line);
    statusline("SPC/N NEXT  P PREV  B/F HIST  O OPEN  S SEARCH  T TITLES  L LINK  ? HELP  Q QUIT");
}
/* Return 1 for an article page, 2 for an image, or 0 for error.
 * A2FOLLOW resolves global link IDs on the server without a large
 * local link directory. An image never changes the text/navigation. */
static HIGH int fetch(Nav *n,uint16_t link)
{
    char *p;
    uint8_t row;
    error[0]=0;net_error=NULL;rxpos=rxlen=0;remaining=0;
    p=append(request,link?"WIKI/1\tA2FOLLOW\tASCII\tPLAIN22\t":"WIKI/1\tA2PAGE\tASCII\tPLAIN22\t");
    p=decimal(p,columns);*p++='\t';
    p=append(p,modes[n->mode]);*p++=':';p=decimal(p,n->page);
    if(link){*p++=':';p=decimal(p,link);}
    *p++='\t';p=append(p,n->query);*p++='\n';*p=0;
    statusline("CONNECTING... ESC CANCELS");
    if(!net_open())goto fail;
    if(!net_send((const uint8_t *)request,(uint16_t)(p-request)))goto fail;
    statusline("RECEIVING... ESC CANCELS");
    if(!response()||!readline(1))goto fail;
    if(!strcmp(line,"A2I")) {
        if(remaining!=16384UL)goto fail;
        if(!body_read(screens,PAGE_BYTES)||
           !body_read(shadow_low,SHADOW_LOW)||
           !body_read(screens+PAGE_BYTES,PAGE_BYTES-SHADOW_LOW))goto fail;
        net_close();
        statusline("COPYING DHGR... ANY KEY RETURNS");
        copy_aux();graphics_mode();(void)key();text_mode();
        return 2;
    }
    if(!page_header(n))goto fail;
    for(row=1;row<=ROWS;row++) {
        if(!readline(1)||strlen(line)>columns)goto fail;
        textline(row,line);
    }
    if(remaining)goto fail;
    net_close();footer(n);return 1;
fail:
    if(!error[0])set_error(net_error?net_error:"Invalid or incomplete response");
    net_close();return 0;
}
static HIGH void push(const Nav *n)
{
    hist_count=hist_pos+1;
    if(hist_count==HISTORY) {
        memmove(history,history+1,(HISTORY-1)*sizeof(Nav));
        hist_count--;
    }
    history[hist_count]=*n;hist_pos=hist_count++;
}
/* First key may be a digit when a link number is typed directly. */
static HIGH int prompt(const char *label,char *out,uint16_t max,uint8_t first)
{
    uint16_t n=0,tail;
    uint8_t c,available;
    char display[81],*p;
    out[0]=0;
    if(first){out[n++]=(char)first;out[n]=0;}
    for(;;) {
        p=append(display,label);*p++=' ';
        available=columns-(uint8_t)(p-display)-1;
        tail=n>available?n-available:0;
        p=append(p,out+tail);*p++='_';*p=0;
        textline(23,display);
        c=key();
        if(c==27)return 0;
        if(c==13)return n!=0;
        if(c==8||c==127){if(n)out[--n]=0;}
        else if(c>=32&&c<=126&&n<max){out[n++]=(char)c;out[n]=0;}
    }
}
static HIGH void help(void)
{
    clear();
    textline(0,"RETROWIKI A2 0.9.2 - UTHERNET II");
    textline(2,"O: OPEN ARTICLE       S: FULL TEXT SEARCH");
    textline(3,"T: TITLE SUGGESTIONS  A: RANDOM ARTICLE");
    textline(5,"SPACE/N/^F: NEXT PAGE    P/^B: PREVIOUS PAGE");
    textline(6,"B/F: BACK/FORWARD HISTORY");
    textline(8,"L OR NUMBER: FOLLOW [Lnn] THEN RETURN");
    textline(9,"IMAGE LINKS DISPLAY MONO DHGR; ANY KEY RETURNS");
    textline(11,"R: REFRESH   ?: HELP    Q: QUIT");
    textline(12,"ESC CANCELS NETWORK REQUEST OR INPUT");
    textline(14,"OFFLINE WIKIPEDIA VIA RETROWIKI SERVER");
    statusline("ANY KEY: RETURN");(void)key();
}
static HIGH void idle_screen(void)
{
    clear();textline(0,"RETROWIKI A2 0.9.2");
    textline(2,"O OPEN ARTICLE   S SEARCH WIKIPEDIA");
    textline(3,"T TITLE SEARCH   A RANDOM   Q QUIT");
    statusline("O OPEN  S SEARCH  T TITLES  A RANDOM  ? HELP  Q QUIT");
}
static HIGH void failed(void)
{
    statusline(error);
}
static HIGH void run(void)
{
    uint8_t c,result,action,target;
    uint16_t link;
    const char *p;
    int32_t v;
    idle_screen();
    for(;;) {
        c=key();if(c>='a'&&c<='z')c-=32;
        if(c=='Q')return;
        action=0;link=0;target=hist_pos;
        if(c=='O'||c=='S'||c=='T'||c=='A') {
            memset(&candidate,0,sizeof candidate);
            candidate.mode=c=='O'?GET:c=='S'?SEARCH:c=='T'?TITLES:RANDOM;
            if(c!='A'&&!prompt(c=='O'?"ARTICLE TITLE:":"SEARCH:",candidate.query,QUERY_MAX,0)) {
                if(hist_count)footer(&history[hist_pos]);else idle_screen();continue;
            }
            action=1;
        } else if(c=='?') {
            help();
            if(hist_count){candidate=history[hist_pos];action=2;}else idle_screen();
        } else if(hist_count) {
            candidate=history[hist_pos];
            if(c==' '||c=='N'||c==6||c==21) {
                if(candidate.page+1<candidate.pages){candidate.page++;action=2;}
            } else if(c=='P'||c==2||c==8) {
                if(candidate.page){candidate.page--;action=2;}
            } else if(c=='B'||c=='F') {
                if(c=='B'&&hist_pos)target=hist_pos-1;
                if(c=='F'&&hist_pos+1<hist_count)target=hist_pos+1;
                if(target!=hist_pos){candidate=history[target];action=2;}
            } else if(c=='R')action=2;
            else if(c=='L'||(c>='0'&&c<='9')) {
                if(prompt("LINK NUMBER:",line,5,c=='L'?0:c)) {
                    p=line;
                    if(parse_number(&p,&v)&&!*p&&v>=1&&v<=4096){link=(uint16_t)v;action=1;}
                    else statusline("INVALID LINK NUMBER");
                } else footer(&history[hist_pos]);
            }
        }
        if(!action)continue;
        result=fetch(&candidate,link);
        if(!result){failed();continue;}
        if(result==2){if(hist_count)footer(&history[hist_pos]);continue;}
        if(action==1) {
            if(!hist_count){history[0]=candidate;hist_count=1;hist_pos=0;}
            else push(&candidate);
        } else {hist_pos=target;history[hist_pos]=candidate;}
    }
}
int main(void)
{
    text_mode();clear();
#ifndef UI_TEST
    if((uintptr_t)screens!=0x4000u || (uintptr_t)shadow_low!=0x0800u) {
        textline(0,"DHGR LAYOUT ERROR - CHECK LINKER MAP");
        (void)key();return 1;
    }
#endif
    textline(0,"READING RETROWIKI.CFG...");
    if(!config_load()){textline(2,config_error);(void)key();return 1;}
    textline(0,cfg.dhcp?"DHCP / INITIALIZING UTHERNET II...":"INITIALIZING UTHERNET II...");
    if(!net_init()){textline(2,net_error);(void)key();return 1;}
    run();net_close();text_mode();clear();columns=40;text_mode();return 0;
}

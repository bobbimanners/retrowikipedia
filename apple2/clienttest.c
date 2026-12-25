/* Native syntax/protocol and video-bank tests. No real network or switches. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#define UI_TEST
#define main a2_main
#include "retrowiki.c"
#undef main

static uint8_t wire[17000];
static size_t wirelen,wirepos;
static char sent[320];
static uint8_t copied,closed;
static uint8_t aux_memory[65536];
const char *net_error,*net_phase;
uint8_t net_sr,net_ir,config_stage;
uint8_t config_read(void){return 0;}
static uint8_t fake_key=' ';
uint8_t test_key(void){return fake_key;}
void copy_aux(void)
{
    memcpy(aux_memory+0x4000,shadow_low,SHADOW_LOW);
    memcpy(aux_memory+0x4000+SHADOW_LOW,screens+PAGE_BYTES,PAGE_BYTES-SHADOW_LOW);
    copied++;
}
void copy_text_aux(void){memcpy(aux_memory+auxaddr,auxtext,40);}
int net_init(void){return 1;}
int net_open(void){wirepos=0;closed=0;net_error=NULL;return 1;}
int net_send(const uint8_t *p,uint16_t n){assert(n<sizeof sent);memcpy(sent,p,n);sent[n]=0;return 1;}
uint16_t net_read(uint8_t *p,uint16_t n)
{
    if(n>17)n=17; /* deliberately fragment every response */
    if(n>wirelen-wirepos)n=(uint16_t)(wirelen-wirepos);
    memcpy(p,wire+wirepos,n);wirepos+=n;return n;
}
void net_close(void){closed=1;}
static void framed(const void *p,size_t n,const char *status)
{
    int h=sprintf((char *)wire,"%s %lu\n",status,(unsigned long)n);
    memcpy(wire+h,p,n);wirelen=(size_t)h+n;
}
int main(void)
{
    static const char body[]="A2P PATH 0 2\nToronto\n"
                             "ABC [L1]\n\n\n\n\n\n\n\n\n\n"
                             "\n\n\n\n\n\n\n\n\n\n"
                             "PENULTIMATE\nLAST ROW\n";
    static uint8_t picture[16388];
    Nav n;
    uint16_t a,i;
    memset(&n,0,sizeof n);n.mode=GET;strcpy(n.query,"Toronto");
    framed(body,sizeof body-1,"OK");
    assert(fetch(&n,0)==1 && closed);
    assert(!strcmp(sent,"WIKI/1\tA2PAGE\tASCII\tPLAIN22\t80\tGET:0\tToronto\n"));
    assert(n.mode==PATH&&n.page==0&&n.pages==2&&!strcmp(n.query,"Toronto"));
    a=0x480; /* text row 1; even chars AUX, odd MAIN */
    assert(aux_memory[a]==('A'|128)&&test_memory[a]==('B'|128));
    assert(aux_memory[a+1]==('C'|128));
    /* Recovered rows are text, bottom row is inverse, not flashing. */
    assert(aux_memory[0x6d0]==('P'|128)); /* row 21 */
    assert(aux_memory[0x750]==('L'|128)); /* row 22 */
    assert(aux_memory[0x7d0]==('S'&63)&&test_memory[0x7d0]==('P'&63));
    for(i=0;i<40;i++)assert(aux_memory[0x7d0+i]<64&&test_memory[0x7d0+i]<64);
    fake_key=27;
    assert(!prompt("LINK NUMBER:",line,5,0));
    assert(aux_memory[0x6d0]==('P'|128)&&aux_memory[0x750]==('L'|128));
    fake_key=' ';
    footer(&n);
    memcpy(picture,"A2I\n",4);
    for(i=0;i<8192;i++){picture[4+i]=(uint8_t)(i&127);picture[8196+i]=(uint8_t)((i+1)&127);}
    framed(picture,sizeof picture,"OK");
    assert(fetch(&n,1)==2 && copied==1 && closed);
    assert(!strcmp(sent,"WIKI/1\tA2FOLLOW\tASCII\tPLAIN22\t80\tPATH:0:1\tToronto\n"));
    assert(!memcmp(screens,picture+4,8192));
    assert(!memcmp(aux_memory+0x4000,picture+8196,8192));
    assert(aux_memory[a]==('A'|128)&&test_memory[a]==('B'|128)); /* text survived */
    framed("No such page\n",13,"ERR");
    assert(fetch(&n,0)==0&&closed&&!strcmp(error,"No such page"));
    framed("A2I\n",4,"OK");
    assert(fetch(&n,1)==0&&copied==1); /* never display truncated bitmap */
    hist_count=1;hist_pos=0;history[0]=n;
    for(i=0;i<8;i++){n.page=i;push(&n);}
    assert(hist_count==HISTORY&&hist_pos==HISTORY-1&&history[hist_pos].page==7);
    puts("Apple II client: framing, fragmented text, 80-column banks, DHGR, errors and history OK");
    return 0;
}

#include "config.h"
#include <string.h>
Config cfg;
const char *config_error;
extern uint8_t config_read(void);
extern uint8_t config_stage;
static HIGH int digit(char c) { return c>='0' && c<='9'; }
__attribute__((noinline)) int parse_number(const char **p,int32_t *out)
{
    const char *s=*p;
    uint32_t n=0,limit=2147483647UL;
    uint8_t neg=0,d;
    while(*s==' ') ++s;
    if(*s=='-') { neg=1; s++; }
    if(*s<'0'||*s>'9') return 0;
    while(*s>='0'&&*s<='9') {
        d=(uint8_t)(*s++-'0');
        if(n>limit/10 || (n==limit/10 && d>limit%10)) return 0;
        n=n*10+d;
    }
    if(*s && *s!=' ') return 0;
    *out=neg?-(int32_t)n:(int32_t)n;
    *p=s; return 1;
}
static HIGH int num(const char *p,int32_t *v)
{
    return parse_number(&p,v) && !*p;
}
HIGH int ip_parse(const char *p,uint8_t *out)
{
    uint16_t n; uint8_t i,d;
    for(i=0;i<4;i++) {
        n=0; d=0;
        while(digit(*p)) {
            if(++d>3) return 0;
            n=n*10+*p++-'0';
        }
        if(!d || n>255) return 0;
        out[i]=(uint8_t)n;
        if(i!=3 && *p++!='.') return 0;
    }
    return !*p;
}
static HIGH int hex(char c)
{
    if(digit(c)) return c-'0';
    if(c>='a' && c<='f') return c-'a'+10;
    if(c>='A' && c<='F') return c-'A'+10;
    return -1;
}
static HIGH int mac_parse(const char *p)
{
    uint8_t i; int a,b;
    for(i=0;i<6;i++) {
        if(!p[0] || !p[1]) return 0;
        a=hex(*p++); b=hex(*p++);
        if(a<0 || b<0) return 0;
        cfg.mac[i]=(uint8_t)((a<<4)|b);
        if(i!=5 && *p++!=':') return 0;
    }
    return !*p && !(cfg.mac[0]&1);
}
static HIGH int field(const char *k,const char *v)
{
    int32_t n;
    if(!strcmp(k,"slot")) { if(!num(v,&n)||n<1||n>7)return 0;cfg.slot=(uint8_t)n; }
    else if(!strcmp(k,"mode")) {
        if(!strcmp(v,"dhcp")) cfg.dhcp=1;
        else if(!strcmp(v,"static")) cfg.dhcp=0; else return 0;
    }
    else if(!strcmp(k,"ip")) return ip_parse(v,cfg.ip);
    else if(!strcmp(k,"mask")) return ip_parse(v,cfg.mask);
    else if(!strcmp(k,"gateway")) return ip_parse(v,cfg.gateway);
    else if(!strcmp(k,"dns")) return ip_parse(v,cfg.dns);
    else if(!strcmp(k,"mac")) return mac_parse(v);
    else if(!strcmp(k,"server")) { if(!*v||strlen(v)>=sizeof cfg.host)return 0; strcpy(cfg.host,v); }
    else if(!strcmp(k,"port")) { if(!num(v,&n)||n<1||n>65535L)return 0;cfg.port=(uint16_t)n; }
    else if(!strcmp(k,"lat_e6")) { if(!num(v,&n)||n<-85051128L||n>85051128L)return 0;cfg.lat=n; }
    else if(!strcmp(k,"lon_e6")) { if(!num(v,&n)||n<-180000000L||n>180000000L)return 0;cfg.lon=n; }
    else if(!strcmp(k,"span")) { if(!num(v,&n)||n<10||n>10000000L)return 0;cfg.span=n; }
    else return 0;
    return 1;
}
static HIGH char *trim(char *p)
{
    char *e;
    while(*p==' '||*p=='\t') ++p;
    e=p+strlen(p);
    while(e>p && (e[-1]==' '||e[-1]=='\t')) *--e=0;
    return p;
}
HIGH int config_parse(char *p)
{
    char *line,*end,*eq,*comment,*q;
    /* Normalize high-bit Apple ASCII and optional UTF-8 BOM/DOS EOF. */
    if((uint8_t)p[0]==0xef && (uint8_t)p[1]==0xbb && (uint8_t)p[2]==0xbf) p+=3;
    for(q=p;*q;q++) { *q&=127; if(*q==26) { *q=0;break; } }
    memset(&cfg,0,sizeof cfg);
    cfg.slot=3;cfg.dhcp=1;cfg.port=8086;
    cfg.mask[0]=cfg.mask[1]=cfg.mask[2]=255;
    cfg.mac[0]=2;cfg.mac[1]=0x52;cfg.mac[2]=0x57;cfg.mac[5]=1;
    cfg.lat=43750000L;cfg.lon=-79580000L;cfg.span=6000;
    while(*p) {
        line=p;
        while(*p && *p!='\r' && *p!='\n') ++p;
        if(*p) *p++=0;
        end=line+strlen(line);
        if(end==line) continue;
        comment=strchr(line,'#'); if(comment)*comment=0;
        line=trim(line); if(!*line)continue;
        eq=strchr(line,'='); if(!eq) goto bad;
        *eq++=0;
        if(!field(trim(line),trim(eq))) goto bad;
    }
    if(!cfg.host[0]) { config_error="CONFIG: SERVER REQUIRED";return 0; }
    if(!cfg.dhcp && !(cfg.ip[0]|cfg.ip[1]|cfg.ip[2]|cfg.ip[3])) {
        config_error="CONFIG: STATIC IP REQUIRED";return 0;
    }
    return 1;
bad:
    config_error="CONFIG: BAD KEY OR VALUE";return 0;
}
HIGH int config_load(void)
{
    char *p=(char *)(uintptr_t)0x6000;
    uint8_t i;
    static char msg[]="MLI $00 ERROR $00";
    static const char digits[]="0123456789ABCDEF";
    memset(p,0,1024);
    i=config_read();
    if(i) {
        msg[5]=digits[config_stage>>4]; msg[6]=digits[config_stage&15];
        msg[15]=digits[i>>4]; msg[16]=digits[i&15];
        config_error=msg;return 0;
    }
    if(p[1023]) { config_error="RETROWIKI.CFG TOO LONG";return 0; }
    return config_parse(p);
}

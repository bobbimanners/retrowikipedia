#include "w5100.h"
#include "config.h"
#include <string.h>
/* Do not use C pointer indexing for W5100 I/O: an indexed STA
 * can issue a phantom read and advance the data port. */
extern void wiz_set_slot(uint8_t);
extern uint8_t wiz_get_mode(void);
extern void wiz_set_mode(uint8_t);
extern void wiz_seek(uint16_t);
extern uint8_t wiz_get_data(void);
extern void wiz_put_data(uint8_t);
#define MR 0x0400
#define CR 0x0401
#define IR 0x0402
#define SR 0x0403
#define PORT 0x0404
#define DIPR 0x040c
#define DPORT 0x0410
#define TX_FREE 0x0420
#define TX_WR 0x0424
#define RX_SIZE 0x0426
#define RX_RD 0x0428
#define TX_BASE 0x4000
#define RX_BASE 0x6000
#define MASK 0x07ff
#define POLLS 60000u
const char *net_error;
const char *net_phase;
uint8_t net_sr,net_ir;
static int dhcp_config(void);
static int dns_config(void);
#ifdef NET_TEST
static uint8_t packet_data[1500];
static uint8_t *const packet=packet_data;
#else
static uint8_t *const packet=(uint8_t *)(uintptr_t)0x6000;
#endif
static const uint8_t broadcast[]={255,255,255,255};
static uint16_t local_port=49152;

static uint8_t rd(uint16_t a) { wiz_seek(a); return wiz_get_data(); }
/* Preserve failed status before CLOSE clears it. */
static HIGH void snapshot(void)
{
    net_sr=rd(SR);net_ir=rd(IR);
}
static void wr(uint16_t a,uint8_t v) { wiz_seek(a); wiz_put_data(v); }
static uint16_t rd16(uint16_t a)
{
    uint16_t hi;
    wiz_seek(a); hi=(uint16_t)wiz_get_data()<<8; return hi|wiz_get_data();
}
static uint16_t HIGH stable16(uint16_t a)
{
    uint16_t v=rd16(a),w;
    uint8_t i=8;
    do { w=rd16(a); if(v==w) return w; v=w; } while(--i);
    return 0;
}
static void wr16(uint16_t a,uint16_t v)
{
    wiz_seek(a); wiz_put_data((uint8_t)(v>>8)); wiz_put_data((uint8_t)v);
}
static void block(uint16_t a,const uint8_t *p,uint8_t n)
{
    wiz_seek(a); while(n--) wiz_put_data(*p++);
}
static HIGH int verify(uint16_t a,const uint8_t *p,uint8_t n)
{
    wiz_seek(a);
    while(n--) if(wiz_get_data()!=*p++)return 0;
    return 1;
}
static int HIGH command(uint8_t c)
{
    uint16_t n=POLLS;
    wr(CR,c);
    while(rd(CR)) if(!--n) { net_error="W5100 CMD TIMEOUT"; return 0; }
    return 1;
}
static int HIGH wait_status(uint8_t expect)
{
    uint16_t n=POLLS;
    uint8_t rounds=4;
    do {
        if(rd(SR)==expect) return 1;
        if(rd(IR)&8) { net_error="TCP TIMEOUT"; return 0; }
        if(abort_requested()) { net_error="CANCELLED"; return 0; }
        if(!--n) { if(!--rounds)break; n=POLLS; }
    } while(1);
    net_error="SOCKET STATE TIMEOUT"; return 0;
}
__attribute__((section(".hightext"),noinline)) int net_init(void)
{
    uint16_t n=POLLS;
    wiz_set_slot(cfg.slot);
    net_phase="W5100 RESET";
    if(cfg.dhcp) memset(cfg.ip,0,4);
    wiz_set_mode(0x80);
    while(wiz_get_mode()&0x80) if(!--n) { net_error="NO W5100 IN SLOT"; return 0; }
    wiz_set_mode(3);
    if((wiz_get_mode()&3)!=3) { net_error="NO W5100 IN SLOT"; return 0; }
    block(0x0001,cfg.gateway,4); block(0x0005,cfg.mask,4);
    block(0x0009,cfg.mac,6); block(0x000f,cfg.ip,4);
    wr(0x001a,0x55); wr(0x001b,0x55);
    wr16(0x0017,2000); wr(0x0019,5);
    net_phase="W5100 REGISTER VERIFY";
    if(!verify(0x0001,cfg.gateway,4)||!verify(0x0005,cfg.mask,4)||
       !verify(0x0009,cfg.mac,6)||!verify(0x000f,cfg.ip,4)) {
        snapshot();net_error="W5100 READBACK MISMATCH";return 0;
    }
    if(cfg.dhcp) {
        net_progress("DHCP: REQUESTING ADDRESS...");
        if(!dhcp_config()) return 0;
    }
    if(!ip_parse(cfg.host,cfg.dest)) {
        net_progress("DNS: RESOLVING SERVER...");
        if(!dns_config()) return 0;
    }
    return 1;
}
__attribute__((section(".hightext"),noinline)) void net_close(void)
{
    if(rd(SR)==0x17 || rd(SR)==0x1c) (void)command(8);
    (void)command(0x10); wr(IR,0xff);
}
__attribute__((section(".hightext"),noinline)) int net_open(void)
{
    net_close();
    net_phase="TCP OPEN";
    wr(MR,0x01); wr16(PORT,++local_port);
    if(!command(1) || !wait_status(0x13)) { snapshot();return 0; }
    net_phase="TCP CONNECT";
    block(DIPR,cfg.dest,4); wr16(DPORT,cfg.port);
    if(!command(4) || !wait_status(0x17)) { snapshot();return 0; }
    return 1;
}
__attribute__((section(".hightext"),noinline)) int net_send(const uint8_t *p,uint16_t n)
{
    uint16_t count=POLLS,offset,ptr,i,part,left=n;
    if(!n || n>2048) return 0;
    while(stable16(TX_FREE)<n) {
        if(!--count || abort_requested() || (rd(SR)!=0x17 && rd(SR)!=0x22)) {
            net_error="SEND BUFFER TIMEOUT"; return 0;
        }
    }
    ptr=rd16(TX_WR); offset=ptr&MASK;
    while(left) {
        part=2048-offset; if(part>left) part=left;
        wiz_seek(TX_BASE+offset);
        for(i=0;i<part;i++) wiz_put_data(*p++);
        left-=part; offset=0;
    }
    wr16(TX_WR,ptr+n); wr(IR,0x18);
    if(!command(0x20)) return 0;
    count=POLLS;
    do {
        uint8_t flags=rd(IR);
        if(flags&0x10) { wr(IR,0x10); return 1; }
        if((flags&8) || abort_requested()) break;
    } while(--count);
    net_error="SEND TIMEOUT"; return 0;
}
__attribute__((section(".hightext"),noinline)) uint16_t net_read(uint8_t *p,uint16_t capacity)
{
    uint16_t count=POLLS,n,ptr,offset,part,left,i;
    uint8_t rounds=4,status;
    do {
        if(abort_requested()) { net_error="CANCELLED"; return 0; }
        /* Read state before RX size: a final data segment and FIN can
         * arrive between those two register reads. CLOSE_WAIT ($1C)
         * is a half-closed TCP socket, not loss of buffered data. */
        status=rd(SR);
        n=stable16(RX_SIZE);
        if(!n && status==0x1c)n=stable16(RX_SIZE);
        if(n) break;
        if(rd(IR)&8) { net_error="TCP TIMEOUT"; return 0; }
        if(status!=0x17 && status!=0x22) {
            net_error="TCP CLOSED BEFORE END OF RESPONSE"; return 0;
        }
        if(!--count) { if(!--rounds)break; count=POLLS; }
    } while(1);
    if(!n) { net_error="RECEIVE TIMEOUT"; return 0; }
    if(n>capacity) n=capacity;
    ptr=rd16(RX_RD); offset=ptr&MASK; left=n;
    while(left) {
        part=2048-offset; if(part>left) part=left;
        wiz_seek(RX_BASE+offset);
        for(i=0;i<part;i++) *p++=wiz_get_data();
        left-=part; offset=0;
    }
    wr16(RX_RD,ptr+n);
    if(!command(0x40)) return 0;
    wr(IR,4);
    return n;
}

/* UDP uses the same socket and rings, only before the map is rendered.
 * W5100 UDP RX consists of 4-byte source IP, 2-byte port, 2-byte length
 * and the actual datagram. Limit a datagram to Ethernet-sized packets. */
static HIGH int udp_open(uint16_t port)
{
    net_close();
    net_phase="UDP OPEN";
    wr(MR,2); wr16(PORT,port);
    if(!command(1)||!wait_status(0x22)) { snapshot();return 0; }
    return 1;
}
static HIGH int udp_send(const uint8_t *dest,uint16_t port,uint16_t n)
{
    block(DIPR,dest,4); wr16(DPORT,port);
    return net_send(packet,n);
}
static HIGH uint16_t udp_read(uint16_t port,const uint8_t *source)
{
    uint8_t head[8];
    uint16_t len,got=0,k;
    if(net_read(head,8)!=8) return 0;
    len=((uint16_t)head[6]<<8)|head[7];
    if(!len || len>1500) return 0;
    while(got<len) {
        k=net_read(packet+got,len-got); if(!k)return 0;got+=k;
    }
    if((((uint16_t)head[4]<<8)|head[5])!=port) return 0;
    if(source && memcmp(head,source,4)) return 0;
    return len;
}
static uint8_t xid[4],offered[4],server[4];
static HIGH uint16_t dhcp_packet(uint8_t type)
{
    uint16_t n=240;
    memset(packet,0,300);
    packet[0]=1;packet[1]=1;packet[2]=6;
    memcpy(packet+4,xid,4);packet[10]=128;
    memcpy(packet+28,cfg.mac,6);
    packet[236]=99;packet[237]=130;packet[238]=83;packet[239]=99;
    packet[n++]=53;packet[n++]=1;packet[n++]=type;
    if(type==3) {
        packet[n++]=50;packet[n++]=4;memcpy(packet+n,offered,4);n+=4;
        packet[n++]=54;packet[n++]=4;memcpy(packet+n,server,4);n+=4;
    }
    packet[n++]=55;packet[n++]=3;packet[n++]=1;packet[n++]=3;packet[n++]=6;
    packet[n++]=255;
    return 300;
}
static HIGH int dhcp_reply(uint16_t len,uint8_t wanted)
{
    uint16_t i=240;
    uint8_t code,n,type=0,have_server=0;
    if(len<240 || packet[0]!=2 || memcmp(packet+4,xid,4) ||
       memcmp(packet+28,cfg.mac,6) || packet[236]!=99 || packet[237]!=130 ||
       packet[238]!=83 || packet[239]!=99) return 0;
    /* First scan validates the entire options stream and reply type. */
    while(i<len) {
        code=packet[i++];if(code==0)continue;if(code==255)break;
        if(i==len)return 0;
        n=packet[i++];if(n>len-i)return 0;
        if(code==53 && n==1)type=packet[i];
        if(code==54 && n==4)have_server=1;
        i+=n;
    }
    if(type!=wanted || (wanted==2 && !have_server)) return 0;
    if(!(packet[16]|packet[17]|packet[18]|packet[19]))return 0;
    if(wanted==2)memcpy(offered,packet+16,4);
    else memcpy(cfg.ip,packet+16,4);
    i=240;
    while(i<len) {
        code=packet[i++];if(code==0)continue;if(code==255)break;
        n=packet[i++];
        if(code==54 && n==4)memcpy(server,packet+i,4);
        if(code==1 && n==4)memcpy(cfg.mask,packet+i,4);
        if(code==3 && n>=4)memcpy(cfg.gateway,packet+i,4);
        if(code==6 && n>=4)memcpy(cfg.dns,packet+i,4);
        i+=n;
    }
    return 1;
}
static HIGH int dhcp_config(void)
{
    uint8_t tries,readtries;
    uint16_t n;
    xid[0]=cfg.mac[2]^0x52;xid[1]=cfg.mac[3]^0x4d;
    xid[2]=cfg.mac[4];xid[3]=cfg.mac[5];
    for(tries=0;tries<3;tries++) {
        ++xid[3];
        if(!udp_open(68))break;
        net_phase="DHCP DISCOVER SEND";
        if(!udp_send(broadcast,67,dhcp_packet(1))) { snapshot();continue; }
        net_phase="DHCP WAIT OFFER";
        for(readtries=0;readtries<3;readtries++) {
            n=udp_read(67,0);if(!n) { snapshot();break; }
            if(dhcp_reply(n,2)) {
                net_progress("DHCP: OFFER RECEIVED; REQUESTING...");
                net_phase="DHCP REQUEST SEND";
                if(!udp_send(broadcast,67,dhcp_packet(3))) { snapshot();break; }
                net_phase="DHCP WAIT ACK";
                n=udp_read(67,0);
                if(dhcp_reply(n,5)) {
                    net_close();
                    block(0x0001,cfg.gateway,4);block(0x0005,cfg.mask,4);
                    block(0x000f,cfg.ip,4);
                    return 1;
                }
                snapshot();break;
            }
        }
    }
    net_close();net_error="DHCP FAILED (CHECK NETWORK)";return 0;
}
/* Minimal IPv4 DNS resolver: standard unicast A query through configured
 * resolver. Supports compressed names while scanning RR owners. */
static HIGH uint16_t skip_name(uint16_t i,uint16_t n)
{
    uint8_t k;
    while(i<n) {
        k=packet[i++];
        if(!k)return i;
        if((k&192)==192)return i<n?i+1:0;
        if(k>63 || k>n-i)return 0;
        i+=k;
    }
    return 0;
}
static HIGH int dns_config(void)
{
    uint16_t i=12,n,answer,k,rdlen,type,cls;
    uint8_t len;
    const char *p=cfg.host,*start;
    if(!(cfg.dns[0]|cfg.dns[1]|cfg.dns[2]|cfg.dns[3])) {
        net_error="CONFIG: DNS REQUIRED FOR HOST";return 0;
    }
    memset(packet,0,12);packet[0]=0x52;packet[1]=0x4d;
    packet[2]=1;packet[5]=1;
    while(*p) {
        start=p;while(*p && *p!='.')++p;
        len=(uint8_t)(p-start);
        if(!len || len>63)goto fail;
        packet[i++]=len;memcpy(packet+i,start,len);i+=len;
        if(*p)++p;
    }
    packet[i++]=0;packet[i++]=0;packet[i++]=1;packet[i++]=0;packet[i++]=1;
    if(!udp_open(++local_port))goto fail;
    net_phase="DNS SEND";
    if(!udp_send(cfg.dns,53,i))goto fail;
    net_phase="DNS WAIT REPLY";
    n=udp_read(53,cfg.dns);
    if(n<12 || packet[0]!=0x52 || packet[1]!=0x4d ||
       !(packet[2]&128) || (packet[2]&2) || (packet[3]&15) ||
       packet[4]!=0 || packet[5]!=1)goto fail;
    answer=((uint16_t)packet[6]<<8)|packet[7];
    i=skip_name(12,n);if(!i || n-i<4)goto fail;i+=4;
    for(k=0;k<answer;k++) {
        i=skip_name(i,n);if(!i||n-i<10)goto fail;
        type=((uint16_t)packet[i]<<8)|packet[i+1];
        cls=((uint16_t)packet[i+2]<<8)|packet[i+3];
        rdlen=((uint16_t)packet[i+8]<<8)|packet[i+9];i+=10;
        if(rdlen>n-i)goto fail;
        if(type==1 && cls==1 && rdlen==4) {
            memcpy(cfg.dest,packet+i,4);net_close();return 1;
        }
        i+=rdlen;
    }
fail:
    snapshot();net_close(); net_error="DNS LOOKUP FAILED"; return 0;
}

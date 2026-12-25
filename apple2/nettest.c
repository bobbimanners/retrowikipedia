/* Native W5100 receive regression tests using a register/ring mock.
 * The real net_read is compiled without changing its control flow. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "w5100.h"

#define CR 0x0401
#define IR 0x0402
#define SR 0x0403
#define RX_SIZE 0x0426
#define RX_RD 0x0428
#define RX_BASE 0x6000
#define MASK 0x07ff

static uint8_t reg[0x6800];
static uint16_t addr, produced;
static uint8_t fin_on_status, cancelled, commands;
static const uint8_t tail[] = {1,2,3,4,5,6,7,8};
static uint16_t get16(uint16_t a)
{
    return ((uint16_t)reg[a]<<8)|reg[a+1];
}
static void put16(uint16_t a,uint16_t n)
{
    reg[a]=(uint8_t)(n>>8);reg[a+1]=(uint8_t)n;
}
static void queue(const uint8_t *p,uint16_t n)
{
    while(n--)reg[RX_BASE+(produced++ & MASK)]=*p++;
    put16(RX_SIZE,produced-get16(RX_RD));
}
void wiz_set_slot(uint8_t s){(void)s;}
uint8_t wiz_get_mode(void){return 3;}
void wiz_set_mode(uint8_t m){(void)m;}
void wiz_seek(uint16_t a){addr=a;}
uint8_t wiz_get_data(void)
{
    if(addr==SR && fin_on_status) {
        fin_on_status=0;
        queue(tail,sizeof tail);
        reg[SR]=0x1c;
    }
    return reg[addr++];
}
void wiz_put_data(uint8_t d)
{
    if(addr==CR && d==0x40) {
        commands++;
        put16(RX_SIZE,produced-get16(RX_RD));
        reg[CR]=0;
    } else if(addr==IR)reg[IR]&=(uint8_t)~d;
    else reg[addr]=d;
    addr++;
}
int abort_requested(void){return cancelled;}
void net_progress(const char *s){(void)s;}
uint8_t config_stage;
uint8_t config_read(void){return 0;}
static void reset(uint8_t status,uint16_t ptr)
{
    memset(reg,0,sizeof reg);
    net_error=NULL;fin_on_status=cancelled=commands=0;
    reg[SR]=status;produced=ptr;put16(RX_RD,ptr);
}
int main(void)
{
    uint8_t buf[8];
    /* Former bug: RX size reads zero, then final data + FIN arrive
     * before SR is read. Last bytes wrap round the physical 2K ring. */
    reset(0x17,0x07fc);
    fin_on_status=1;
    assert(net_read(buf,3)==3);
    assert(!memcmp(buf,tail,3));
    assert(reg[SR]==0x1c && get16(RX_SIZE)==5);
    assert(net_read(buf,8)==5);
    assert(!memcmp(buf,tail+3,5));
    assert(get16(RX_SIZE)==0 && get16(RX_RD)==0x0804 && commands==2);
    assert(!net_read(buf,8));
    assert(!strcmp(net_error,"TCP CLOSED BEFORE END OF RESPONSE"));
    /* Already half closed, with buffered data. */
    reset(0x1c,0xfffc);queue(tail,sizeof tail);
    assert(net_read(buf,8)==8 && !memcmp(buf,tail,8));
    assert(get16(RX_RD)==4 && get16(RX_SIZE)==0);
    /* Ordinary established and UDP reads still work. */
    reset(0x17,0);queue(tail,sizeof tail);
    assert(net_read(buf,8)==8 && !memcmp(buf,tail,8));
    reset(0x22,0);queue(tail,sizeof tail);
    assert(net_read(buf,8)==8 && !memcmp(buf,tail,8));
    reset(0x17,0);reg[IR]=8;
    assert(!net_read(buf,8) && !strcmp(net_error,"TCP TIMEOUT"));
    reset(0x17,0);cancelled=1;
    assert(!net_read(buf,8) && !strcmp(net_error,"CANCELLED"));
    reset(0x17,0);queue(tail,sizeof tail);cancelled=1;
    assert(!net_read(buf,8) && get16(RX_SIZE)==8 && !commands);
    reset(0,0);
    assert(!net_read(buf,8) && !strcmp(net_error,"TCP CLOSED BEFORE END OF RESPONSE"));
    puts("W5100: final data/FIN race, ring wrap, EOF, timeout and cancellation OK");
    return 0;
}

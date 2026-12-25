#ifndef RETROWIKI_W5100_H
#define RETROWIKI_W5100_H
#include <stdint.h>
/* Single socket; all calls return 0 on failure except net_read, which
 * returns a positive byte count or zero on EOF, timeout or cancellation. */
int net_init(void);
int net_open(void);
int net_send(const uint8_t *p,uint16_t n);
uint16_t net_read(uint8_t *p,uint16_t capacity);
void net_close(void);
extern const char *net_error,*net_phase;
extern uint8_t net_sr,net_ir;
int abort_requested(void);
void net_progress(const char *);
#endif

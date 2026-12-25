#ifndef RETROWIKI_CONFIG_H
#define RETROWIKI_CONFIG_H
#include <stdint.h>
typedef struct {
    uint8_t slot,dhcp,ip[4],mask[4],gateway[4],dns[4],mac[6],dest[4];
    uint16_t port;
    int32_t lat,lon,span;
    char host[64];
} Config;
extern Config cfg;
extern const char *config_error;
int config_load(void);
int ip_parse(const char *,uint8_t *);
int config_parse(char *);
int parse_number(const char **,int32_t *);
#define HIGH __attribute__((section(".hightext"),noinline))
#endif

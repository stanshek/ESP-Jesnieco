// Read lengths and raw samples from vectors.py, using precise buffer sizes for ASan.
#include "ima_voice.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>

static void *receive(size_t n) {
    if (!n) return NULL;
    void *p=malloc(n);
    assert(p && fread(p,1,n,stdin)==n);
    return p;
}

static void compare(const void *a, const void *b, size_t bytes, unsigned which, const char *operation) {
    if (bytes && memcmp(a,b,bytes)) {
        fprintf(stderr,"%s mismatch at case %u, %zu bytes\n",operation,which,bytes);
        exit(1);
    }
}

int main(void) {
    unsigned enc=0, dec=0;
    size_t samples=0, restored=0;
    for (;;) {
        uint32_t n, b;
        assert(fread(&n,sizeof n,1,stdin)==1);
        assert(fread(&b,sizeof b,1,stdin)==1);
        if (b==UINT32_MAX) break;
        if (n!=UINT32_MAX) {
            assert(b==(n+1)/2);
            int16_t *raw=receive(2*n);
            uint8_t *packed=b ? malloc(b) : NULL;
            assert(ima_voice_encode(raw,n,packed)==b);
            uint8_t *expected=receive(b);
            compare(packed,expected,b,enc,"encode");
            samples+=n;
            enc++;
            free(raw);
            free(expected);
            int16_t *pcm=b ? malloc(4*b) : NULL;
            ima_voice_decode(packed,b,pcm);
            int16_t *ref=receive(4*b);
            compare(pcm,ref,4*b,dec,"roundtrip decode");
            free(ref);
            free(pcm);
            free(packed);
        } else {
            uint8_t *packed=receive(b);
            int16_t *pcm=b ? malloc(4*b) : NULL;
            ima_voice_decode(packed,b,pcm);
            int16_t *ref=receive(4*b);
            compare(pcm,ref,4*b,dec,"arbitrary decode");
            free(ref);
            free(pcm);
            free(packed);
        }
        dec++;
        restored+=2*b;
    }
    assert(getchar()==EOF);
    printf("PASS %u encode blocks (%zu samples), %u decode blocks (%zu samples)\n",enc,samples,dec,restored);
    return 0;
}

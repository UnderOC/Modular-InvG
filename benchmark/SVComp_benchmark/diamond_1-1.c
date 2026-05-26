//loop-acceleration\diamond_1-1.c
#include <assert.h>
#include <stdlib.h>

int main(void) {
  unsigned int x = 0;
  unsigned int y = 0;

  while (x < 99) {
    if (y % 2 == 0) {
      x += 2;
      y++;
    } else {
      x++;
      y++;
    }
  }

  __VERIFIER_assert((x % 2) == (y % 2));
}



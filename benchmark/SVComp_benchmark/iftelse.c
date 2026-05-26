//loops-crafted-1\iftelse.c
#include <assert.h>
#include <stdlib.h>

int main() {
  unsigned int n,i,k,j;
  n = 10;
  i = j = k = 0;
  while( i < n ) {
    i = i + 3;
    if(i%2)
	    j = j+3;
    else
	    k = k+3;
    if(n>0)
	    __VERIFIER_assert( (i/2<=j) );
  }
  return 0;
}

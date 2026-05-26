//loops-crafted-1\sumt3.c
#include <assert.h>
#include <stdlib.h>

int main() {
  unsigned int n,i,k,j,l=0;
  n = 10;
  i = 0;
  j = 0;
  k = 0;
  l=0;
  while( l < n ) {
	
	  if(!(l%3))
	    i = i + 1;
	  else if(!(l%2)) 
		  j = j+1;
	  else 
	    k = k+1;
    l = l+1;
  }
  __VERIFIER_assert((i+j+k) == l);
  return 0;
}
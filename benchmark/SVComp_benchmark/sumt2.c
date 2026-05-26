//loops-crafted-1\sumt2.c
#include <assert.h>
#include <stdlib.h>


int main() {
  unsigned int n,i,j,l=0;
  n = 10;
  i = 0;
  j = 0;
  l=0;
  while( l < n ) {
	
	  if(!(l%2))
	    i = i + 1;
	  else 
		  j = j+1;
    l = l+1;
  }
  assert((i+j) == l);
  return 0;
}


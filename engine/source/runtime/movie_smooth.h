// The picture halfway between two pictures of a movie, so that the game's 30 fps movies move at 60 (GitHub #36).
// ov_movie.c hands it over between the two when MOVIE_SMOOTH is on. NV12, width a multiple of 16.
#pragma once
#include <stdint.h>

typedef struct MovieSmooth MovieSmooth;

// threads: how many share the work, the calling one included. NULL when the size is not served or memory is short.
MovieSmooth *movie_smooth_new(int w, int h, int threads);
void movie_smooth_free(MovieSmooth *s);
void movie_smooth_reset(MovieSmooth *s);   // forgets the last picture (a seek, another movie)

// The movie's next picture. 1: mid is the picture halfway between the one given before and this one. 0: there is none to
// show, at the first picture, where the scene changes (the two have nothing in common) and where nothing moved.
int movie_smooth_next(MovieSmooth *s, const uint8_t *nv12, uint8_t *mid);

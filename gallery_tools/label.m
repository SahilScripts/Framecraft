#import <Foundation/Foundation.h>
#import <Vision/Vision.h>
#include <stdio.h>

int main(void) {
    char *line = NULL;
    size_t capacity = 0;
    while (getline(&line, &capacity, stdin) != -1) {
        @autoreleasepool {
            NSString *path = [[NSString stringWithUTF8String:line]
                stringByTrimmingCharactersInSet:[NSCharacterSet newlineCharacterSet]];
            VNImageRequestHandler *handler = [[VNImageRequestHandler alloc]
                initWithURL:[NSURL fileURLWithPath:path] options:@{}];
            VNClassifyImageRequest *request = [VNClassifyImageRequest new];
            NSError *error = nil;
            NSMutableArray *labels = [NSMutableArray array];
            if ([handler performRequests:@[request] error:&error]) {
                for (VNClassificationObservation *item in request.results) {
                    if (item.confidence >= 0.12 && labels.count < 10)
                        [labels addObject:[item.identifier stringByReplacingOccurrencesOfString:@"_" withString:@" "]];
                }
            }
            puts([[labels componentsJoinedByString:@", "] UTF8String]);
            fflush(stdout);
        }
    }
    free(line);
    return 0;
}

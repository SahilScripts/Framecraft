// Stream text boxes for many frames: stdin = repeated [uint32 little-endian length][PNG bytes];
// stdout = one JSON line per frame: [[x, y, w, h], ...] normalised, top-left origin.
// VNDetectTextRectanglesRequest finds text in any script (Hindi included) without reading it.
#import <Foundation/Foundation.h>
#import <Vision/Vision.h>

int main(void) {
    @autoreleasepool {
        NSFileHandle *input = [NSFileHandle fileHandleWithStandardInput];
        NSFileHandle *output = [NSFileHandle fileHandleWithStandardOutput];
        while (YES) {
            @autoreleasepool {
                NSData *head = [input readDataOfLength:4];
                if (head.length < 4) break;
                uint32_t length = 0;
                [head getBytes:&length length:4];
                NSMutableData *png = [NSMutableData dataWithCapacity:length];
                while (png.length < length) {
                    NSData *part = [input readDataOfLength:length - png.length];
                    if (part.length == 0) return 0;
                    [png appendData:part];
                }
                VNDetectTextRectanglesRequest *request = [VNDetectTextRectanglesRequest new];
                request.reportCharacterBoxes = NO;
                VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithData:png options:@{}];
                NSMutableArray *rows = [NSMutableArray array];
                if ([handler performRequests:@[request] error:nil]) {
                    for (VNTextObservation *observation in request.results) {
                        CGRect box = observation.boundingBox;
                        [rows addObject:@[@(CGRectGetMinX(box)), @(1 - CGRectGetMaxY(box)), @(box.size.width), @(box.size.height)]];
                    }
                }
                NSMutableData *line = [[NSJSONSerialization dataWithJSONObject:rows options:0 error:nil] mutableCopy];
                [line appendBytes:"\n" length:1];
                [output writeData:line];
            }
        }
    }
    return 0;
}

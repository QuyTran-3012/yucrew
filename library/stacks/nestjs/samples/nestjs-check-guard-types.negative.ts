// library-expected: TS2367
import { CanActivate, ExecutionContext, Injectable } from '@nestjs/common';

type Request = { user: { id: number }; params: { ownerId: string } };

@Injectable()
export class OwnerGuard implements CanActivate {
  canActivate(context: ExecutionContext): boolean {
    const request = context.switchToHttp().getRequest<Request>();
    return request.user.id === request.params.ownerId;
  }
}

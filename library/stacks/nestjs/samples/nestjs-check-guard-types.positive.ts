import { CanActivate, ExecutionContext, Injectable } from '@nestjs/common';

type Request = { user: { id: number }; params: { ownerId: string } };

@Injectable()
export class OwnerGuard implements CanActivate {
  canActivate(context: ExecutionContext): boolean {
    const request = context.switchToHttp().getRequest<Request>();
    if (!/^[1-9]\d*$/.test(request.params.ownerId)) return false;
    const ownerId = Number(request.params.ownerId);
    return Number.isSafeInteger(ownerId) && request.user.id === ownerId;
  }
}

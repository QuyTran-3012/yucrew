import { CanActivate, ExecutionContext, Injectable } from '@nestjs/common';

type Request = { user: { active: boolean }; params: { ownerId: string } };

@Injectable()
export class ActiveGuard implements CanActivate {
  canActivate(context: ExecutionContext): boolean {
    const request = context.switchToHttp().getRequest<Request>();
    return request.user.active;
  }
}

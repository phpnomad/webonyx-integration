<?php

namespace PHPNomad\GraphQL\Webonyx\Strategies;

use GraphQL\Error\CoercionError;
use GraphQL\Error\Error;
use GraphQL\Error\FormattedError;
use GraphQL\Executor\Executor;
use GraphQL\GraphQL;
use GraphQL\Language\AST\VariableDefinitionNode;
use GraphQL\Type\Definition\InputObjectType;
use GraphQL\Type\Definition\ListOfType;
use GraphQL\Type\Definition\NonNull;
use GraphQL\Type\Definition\Type;
use GraphQL\Type\Schema;
use GraphQL\Utils\AST;
use GraphQL\Utils\BuildSchema;
use PHPNomad\Di\Interfaces\InstanceProvider;
use PHPNomad\GraphQL\Interfaces\GraphQLStrategy;
use PHPNomad\GraphQL\Interfaces\ResolverContext;
use PHPNomad\GraphQL\Interfaces\TypeDefinition;

class WebonyxGraphQLStrategy implements GraphQLStrategy
{
    /** @var callable[] */
    private array $typeDefinitionGetters = [];

    private ?Schema $schema = null;

    public function __construct(private readonly InstanceProvider $container)
    {
    }

    public function registerTypeDefinition(callable $definitionGetter): void
    {
        $this->typeDefinitionGetters[] = $definitionGetter;
        $this->schema = null;
    }

    public function execute(string $query, array $variables, ResolverContext $context): array
    {
        if ($this->schema === null) {
            $this->schema = $this->buildSchema();
        }

        $result = GraphQL::executeQuery($this->schema, $query, null, $context, $variables);
        $result->setErrorFormatter(fn(\Throwable $error): array => $this->formatError($error));

        return $result->toArray();
    }

    /**
     * @return array{
     *     message: string,
     *     locations?: array<int, array{line: int, column: int}>,
     *     path?: array<int, int|string>,
     *     extensions?: array<string, mixed>
     * }
     */
    private function formatError(\Throwable $error): array
    {
        $formattedError = FormattedError::createFromException($error);
        $coercionError = $error instanceof CoercionError
            ? $error
            : ($error instanceof Error && $error->getPrevious() instanceof CoercionError
                ? $error->getPrevious()
                : null);

        if ($coercionError === null) {
            return $formattedError;
        }

        unset($formattedError['extensions']);

        $variableDefinition = $error instanceof Error
            ? $this->findVariableDefinition($error)
            : null;

        if ($variableDefinition === null) {
            $formattedError['message'] = 'A variable has an invalid value. The value does not match the declared input type.';

            return $formattedError;
        }

        $variableName = $variableDefinition->variable->name->value;
        $inputPath = $variableName . ($coercionError->printInputPath() ?? '');
        $expectedType = $this->findExpectedInputType($variableDefinition, $coercionError);
        $reason = $expectedType === null
            ? 'The value does not match the declared input type.'
            : "Expected a value compatible with type \"{$expectedType}\".";

        $formattedError['message'] = "Variable \"\${$variableName}\" has an invalid value at \"{$inputPath}\". {$reason}";

        return $formattedError;
    }

    private function findVariableDefinition(Error $error): ?VariableDefinitionNode
    {
        foreach ($error->getNodes() ?? [] as $node) {
            if ($node instanceof VariableDefinitionNode) {
                return $node;
            }
        }

        return null;
    }

    private function findExpectedInputType(
        VariableDefinitionNode $variableDefinition,
        CoercionError $coercionError
    ): ?Type {
        if ($this->schema === null) {
            return null;
        }

        $type = AST::typeFromAST([$this->schema, 'getType'], $variableDefinition->type);
        if ($type === null) {
            return null;
        }

        foreach ($coercionError->inputPath ?? [] as $segment) {
            $unwrappedType = $type;
            while ($unwrappedType instanceof NonNull) {
                $unwrappedType = $unwrappedType->getWrappedType();
            }

            if (is_int($segment)) {
                if (! $unwrappedType instanceof ListOfType) {
                    return $type;
                }

                $type = $unwrappedType->getWrappedType();

                continue;
            }

            if (! $unwrappedType instanceof InputObjectType) {
                return $type;
            }

            $field = $unwrappedType->findField($segment);
            if ($field === null) {
                return $type;
            }

            $type = $field->getType();
        }

        return $type;
    }

    private function buildSchema(): Schema
    {
        $sdl = "type Query { _placeholder: Boolean }\ntype Mutation { _placeholder: Boolean }\n";
        $resolverMap = [];

        foreach ($this->typeDefinitionGetters as $getter) {
            /** @var TypeDefinition $definition */
            $definition = ($getter)();
            $sdl .= $definition->getSdl() . "\n";

            foreach ($definition->getResolvers() as $typeName => $fields) {
                foreach ($fields as $fieldName => $resolverClass) {
                    $resolverMap[$typeName][$fieldName] = $resolverClass;
                }
            }
        }

        $container = $this->container;

        $typeConfigDecorator = function (array $typeConfig) use ($resolverMap, &$context, $container): array {
            $typeName = $typeConfig['name'];

            if (isset($resolverMap[$typeName])) {
                $typeResolvers = $resolverMap[$typeName];

                $typeConfig['resolveField'] = function (
                    mixed $rootValue,
                    array $args,
                    ResolverContext $ctx,
                    \GraphQL\Type\Definition\ResolveInfo $info
                ) use ($typeResolvers, $container) {
                    $fieldName = $info->fieldName;

                    if (isset($typeResolvers[$fieldName])) {
                        return $container->get($typeResolvers[$fieldName])->resolve($rootValue, $args, $ctx);
                    }

                    return Executor::defaultFieldResolver($rootValue, $args, $ctx, $info);
                };
            }

            return $typeConfig;
        };

        return BuildSchema::build($sdl, $typeConfigDecorator);
    }
}
